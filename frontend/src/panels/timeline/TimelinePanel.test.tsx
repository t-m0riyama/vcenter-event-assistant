import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Profiler, useEffect, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { TimelineDetectedPattern, TimelineViewItem } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { ALARM_CLUES, ALARM_ID, ALARM_VCENTER, OTHER_ALARM_ID, alarmInterval } from '../../test/alarmCluesFixtures'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { historyDate, historyShortTime } from './detectionHistory'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { DISPLAY_TIME_ZONE_STORAGE_KEY } from '../../datetime/timeZoneStorage'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import { TIMELINE_ENTITY_DEBOUNCE_MS } from '../../hooks/useTimelineViewController'
import { timelineEntryHash } from '../../routing/timelineHash'
import { incidentHash } from '../../routing/incidentHash'
import { ThemeProvider } from '../../theme/ThemeProvider'
import { FakeIntersectionObserver, fireIntersection } from '../../test/fakeIntersectionObserver'
import {
  emptyViewResponse,
  installTimelineFetchMock,
  jsonResponse,
  LOG_ITEM_EXAMPLE,
  METRIC_ITEM_EXAMPLE,
  METRIC_ITEM_LEGACY_EXAMPLE,
  NEW_LOG_PATTERN_EXAMPLE,
  VIEW_RESPONSE_EXAMPLE,
} from '../../test/timelineViewFixtures'
import { TimelinePanel } from './TimelinePanel'
import { NEXT_ACTION_ANNOUNCE_DELAY_MS } from './useInvestigationSteps'
import { ExplainInChatContext } from '../../components/explainInChatContext'
import type { ChatHandoff } from '../../hooks/chatHandoff'

const TEST_TIMEOUT_MS = 15_000
const VC = '11111111-1111-4111-8111-111111111111'
const FIXED_IMPACT_HASH = `/#/timeline?vcenter_id=${VC}&entity_moid=vm-10&from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z`
const DETECTED_PATTERN: TimelineDetectedPattern = {
  pattern_id: 'host-conn-flapping',
  title: 'ホストの切断の繰り返し',
  description: 'ホストの管理ネットワークを確認してください。',
  level: 'error',
  vcenter_id: VC,
  vcenter_name: 'vc-pattern',
  entity_moid: 'host-10',
  entity_name: 'esx-pattern',
  entity_type: 'HostSystem',
  first_utc: '2026-03-21T23:55:00',
  last_utc: '2026-03-22T00:15:00Z',
  event_count: 3,
  event_ids: [11, 12, 13],
  subject: null,
  device_id: null,
}

const CONFIG_CHANGE = {
  kind: 'vm_reconfigure',
  label: 'VM の構成変更',
  first_utc: '2026-03-22T00:08:00Z',
  last_utc: '2026-03-22T00:10:00Z',
  vcenter_id: VC,
  vcenter_name: 'vc-change',
  entity_moid: 'vm-20',
  entity_name: 'vm-change',
  entity_type: 'VirtualMachine',
  user_names: ['operator-a', 'operator-b'],
  event_types: ['vim.event.VmReconfiguredEvent', 'task.success.VirtualMachine.reconfigure'],
  event_count: 3,
  event_ids: [99, 3, 1],
}

const CONFIG_DIFF = {
  id: 1,
  category: 'vm_config',
  category_label: 'VM の構成',
  vcenter_id: VC,
  entity_moid: 'vm-10',
  element: null,
  element_label: null,
  attribute: 'num_cpu',
  attribute_label: 'CPU の数',
  old_value: 2,
  new_value: 4,
  truncated: false,
  changed_after: '2026-03-22T00:05:00Z',
  observed_at: '2026-03-22T00:10:00Z',
}

const DISK_REMOVED = {
  ...CONFIG_DIFF, id: 2, element: 'disk:2000', element_label: 'Hard disk 1',
  attribute: null, attribute_label: null, old_value: { uuid: 'old-uuid' }, new_value: null,
}
const DISK_ADDED = { ...DISK_REMOVED, id: 3, old_value: null, new_value: { uuid: 'new-uuid' } }

function bucket(start: string, total = 0, notable = 0, alert = 0) {
  return {
    bucket_start_utc: start,
    event_total: total,
    event_notable: notable,
    alert,
    metric_breach: 0,
    log_error: 0,
  }
}

/** 3 本の棒と 3 行（2 行はイベント、1 行は VM 無しのアラート）を持つ応答。 */
function populated(
  overrides: Record<string, unknown> = {},
  firstItem: Partial<Pick<TimelineViewItem, 'vcenter_id' | 'ref' | 'timestamp_utc'>> = {},
) {
  const items = [
    {
      id: 'event:1',
      kind: 'event',
      timestamp_utc: '2026-03-22T00:10:00',
      end_utc: '2026-03-22T00:14:00',
      level: 'warning',
      title: 'VmPoweredOffEvent',
      detail: 'vm-a was powered off\nby operator',
      entity_name: 'vm-a',
      entity_type: 'VirtualMachine',
      vcenter_id: VC,
      vcenter_name: 'vc-main',
      score: 55,
      count: 3,
      ref: { event_id: 1, event_type: 'VmPoweredOffEvent', entity_moid: 'vm-10' },
      ...firstItem,
    },
    {
      id: 'alert:2',
      kind: 'alert',
      timestamp_utc: '2026-03-22T00:30:00Z',
      level: 'critical',
      title: 'CPU 高負荷: 発火',
      detail: null,
      entity_name: null,
      vcenter_id: null,
      count: 1,
      ref: { alert_history_id: 2, alert_rule_name: 'CPU 高負荷', alert_state: 'firing' },
    },
    {
      id: 'event:3',
      kind: 'event',
      timestamp_utc: '2026-03-22T00:50:00Z',
      level: 'info',
      title: 'UserLoginSessionEvent',
      detail: 'login',
      entity_name: 'esx01',
      vcenter_id: VC,
      vcenter_name: 'vc-main',
      score: 5,
      count: 1,
      ref: { event_id: 3, event_type: 'UserLoginSessionEvent' },
    },
  ]
  return emptyViewResponse({
    from_utc: '2026-03-22T00:00:00Z',
    to_utc: '2026-03-22T01:00:00Z',
    bucket_seconds: 1200,
    overview: [
      bucket('2026-03-22T00:00:00Z', 4, 2),
      bucket('2026-03-22T00:20:00Z', 1, 0, 1),
      bucket('2026-03-22T00:40:00Z', 1, 0),
    ],
    items,
    total_items: 3,
    highlights: {
      first_signal: items[0],
      top_entities: [
        { entity_name: 'vm-a', entity_moid: 'vm-10', vcenter_id: VC, vcenter_name: 'vc-main', item_count: 3, first_seen_utc: '2026-03-22T00:10:00Z' },
      ],
      new_event_types: [
        { event_type: 'VmPoweredOffEvent', count: 3, first_seen_utc: '2026-03-22T00:10:00Z', max_score: 55 },
      ],
    },
    ...overrides,
  })
}

const onError = vi.fn()
const VIEWER_REASON = 'viewer の権限では使えません（operator 以上）'

function expectViewerButton(button: HTMLElement, sharedReason?: HTMLElement) {
  expect(button).toBeVisible()
  expect(button).toBeDisabled()
  if (sharedReason) {
    expect(button.getAttribute('aria-describedby')?.split(/\s+/)).toContain(sharedReason.id)
  } else {
    expect(button.parentElement).toHaveTextContent(VIEWER_REASON)
  }
  expect(button).toHaveAccessibleDescription(expect.stringContaining(VIEWER_REASON))
  fireEvent.click(button)
}

function renderTimeline(
  { viewer = false, ...extra }: { onOpenSnapshotInMetrics?: (item: never) => void; onOpenInMetrics?: (focus: never) => void; onOpenInChat?: (focus: never) => void; active?: boolean; viewer?: boolean } = {},
) {
  const panel = (
    <ThemeProvider>
      <TimeZoneProvider>
        <TimelinePanel onError={onError} {...extra} />
      </TimeZoneProvider>
    </ThemeProvider>
  )
  return render(viewer ? (
    <AuthContext.Provider value={{
      me: { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' },
      hasRole: (role) => role === 'viewer', logout: vi.fn(), refresh: vi.fn(),
    }}>
      {panel}
    </AuthContext.Provider>
  ) : panel)
}

/** 条件の欄で変えた下書きを「この条件で読み込む」で読み込む（G2）。 */
function loadDraft() {
  fireEvent.click(screen.getByRole('button', { name: 'この条件で読み込む' }))
}

function timelineStyles() {
  const css = new CSSStyleSheet()
  css.replaceSync(readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'TimelinePanel.css'), 'utf8'))
  return Array.from(css.cssRules)
}

function setViewportWidth(width: number) {
  // happy-dom の resize イベントとメディアクエリに幅の変更を届ける。
  const { happyDOM } = window as unknown as { happyDOM: { setViewport: (viewport: { width: number }) => void } }
  act(() => happyDOM.setViewport({ width }))
}

function blurFocusedControlBeforeRemoval(control: HTMLElement) {
  const blurredWhileConnected = vi.fn()
  const removeChild = Node.prototype.removeChild
  // happy-dom は削除時に発火しないため、Chromium と同じく DOM から外す直前に blur と focusout を送る。
  const spy = vi.spyOn(Node.prototype, 'removeChild').mockImplementation(function (this: Node, child: Node) {
    if (document.activeElement === control && child.contains(control)) {
      blurredWhileConnected(control.isConnected)
      control.blur()
    }
    return removeChild.call(this, child)
  })
  return { blurredWhileConnected, restore: () => spy.mockRestore() }
}

function pageScrollTarget(target: HTMLElement) {
  return target.closest<HTMLElement>('.timeline-workbench__column') ?? target
}

describe('TimelinePanel', { timeout: TEST_TIMEOUT_MS }, () => {
  let harness: ReturnType<typeof installTimelineFetchMock>

  const setup = (options: Parameters<typeof installTimelineFetchMock>[0] = {}) => {
    harness = installTimelineFetchMock(options)
    vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
  }
  const answer = async (index: number, data: unknown = populated()) => {
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
    await act(async () => {
      harness.calls[index].resolve(jsonResponse(data))
    })
  }
  const alarmPicker = () => screen.getByRole<HTMLSelectElement>('combobox', { name: '手掛かりを探すアラーム' })
  const openClueComparison = () => fireEvent.click(screen.getByRole('tab', { name: /^初出と平常比較/ }))
  const alarmHistoryResponse = (items = [alarmInterval()]) => jsonResponse({
    items, next_cursor: null, red_count: items.length, yellow_count: 0,
  })
  const setupAlarmClues = () => {
    setup()
    const history = vi.fn(() => alarmHistoryResponse())
    const clues = vi.fn<(url: string, init?: RequestInit) => Response>(() => jsonResponse(ALARM_CLUES))
    // view の応答を制御する harness.calls には専用 API の呼び出しを含めない。
    harness.extra.set('/api/alarms/history', history)
    harness.extra.set('/api/incident-timeline/alarm-clues', clues)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    return { history, clues }
  }
  const mainExport = () => within(screen.getByRole('group', { name: '調査資料を出力' }))
  const markdownExport = { name: '調査資料を Markdown で出力' }
  const zipExport = { name: '調査資料を ZIP で出力' }
  /** 出来事の一覧の行のボタン（ハイライトの同名ボタンと区別する）。 */
  const rowButton = async (name: RegExp) =>
    within(await screen.findByRole('list', { name: '出来事の一覧' })).getByRole('button', { name })
  const openFirstRow = async () => {
    const button = await rowButton(/VmPoweredOffEvent/)
    fireEvent.click(button)
    return button
  }

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: Date.parse('2026-12-04T00:00:00Z') })
    localStorage.clear()
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
    window.history.replaceState(null, '', '/#/timeline')
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('「更新」で、次の自動更新を待たずにアラームの確認状態を読み直す', async () => {
    setup()
    const snapshot = (acknowledged: boolean) => ({
      vcenters: [{ vcenter_id: VC, vcenter_name: 'vc-main', status: 'ready', last_success_at: '2026-03-22T00:11:00Z', red_count: 1, yellow_count: 0 }],
      items: [{
        vcenter_id: VC, alarm_key: 'alarm-key', alarm_name: 'Host health', alarm_moid: 'alarm-1',
        entity_name: 'esx', entity_moid: 'host-1', entity_type: 'HostSystem', severity: 'red',
        triggered_at: '2026-03-22T00:10:00Z', acknowledged,
      }],
      next_cursor: null,
    })
    const alarms = vi.fn(() => jsonResponse(snapshot(true)))
      .mockReturnValueOnce(jsonResponse(snapshot(false)))
    harness.extra.set('/api/alarms/active', alarms)
    renderTimeline()
    await answer(0)
    const summary = screen.getByText('現在のアラーム', { selector: 'summary strong' }).closest('summary')!
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(alarms).toHaveBeenCalledTimes(1)
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    const section = within(screen.getByRole('region', { name: '現在のアラーム' }))
    expect(await section.findByText('未確認')).toBeInTheDocument()
    fireEvent.click(summary)
    expect(details).not.toHaveAttribute('open')
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    expect(alarms).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1)
    expect(await section.findByText('確認済み')).toBeInTheDocument()
    expect(alarms).toHaveBeenCalledTimes(2)
  })

  it('「実行中のタスク」は、現在のアラームの後、選択期間のアラームの前にあり、「更新」で取り直す', async () => {
    setup()
    const tasks = vi.fn((url: string) => {
      void url
      return jsonResponse({
        vcenters: [{ vcenter_id: VC, vcenter_name: 'vc-main', status: 'ready', last_success_at: '2026-03-22T00:11:00Z', running_count: 1, queued_count: 0, long_count: 0, truncated: false, dropped_count: 0 }],
        items: [{
          vcenter_id: VC, task_key: 'task-1', operation: `op-${tasks.mock.calls.length}`, state: 'running', entity_moid: 'vm-1', entity_type: 'VirtualMachine', entity_name: 'vm',
          queued_at: null, started_at: '2026-03-22T00:10:00Z', progress: 10, reason: 'user', is_long: false,
        }],
        next_cursor: null,
      })
    })
    harness.extra.set('/api/tasks/running?', tasks)
    renderTimeline()
    await answer(0)
    const summary = screen.getByText('実行中のタスク', { selector: 'summary strong' }).closest('summary')!
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(tasks).toHaveBeenCalledTimes(1)
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    const section = within(await screen.findByRole('region', { name: '実行中のタスク' }))
    expect(await section.findByText('op-1')).toBeInTheDocument()
    const heads = [...document.querySelectorAll('details.timeline-disclosure')].map((el) => el.className)
    expect(heads.indexOf('timeline-disclosure timeline-current-alarms')).toBeLessThan(heads.indexOf('timeline-disclosure timeline-running-tasks'))
    expect(heads.indexOf('timeline-disclosure timeline-running-tasks')).toBeLessThan(heads.indexOf('timeline-disclosure timeline-alarm-history'))
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1)
    expect(await section.findByText('op-2')).toBeInTheDocument()
    expect(tasks).toHaveBeenCalledTimes(2)
    fireEvent.click(summary)
    expect(details).not.toHaveAttribute('open')
  })

  it('「実行中のタスク」は、vCenter と直接指定した対象の絞り込みに従う', async () => {
    const tasks = vi.fn<(url: string) => ReturnType<typeof jsonResponse>>(() => jsonResponse({ vcenters: [], items: [], next_cursor: null }))
    setup()
    harness.extra.set('/api/tasks/running?', tasks)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await answer(0)
    await waitFor(() => expect(tasks).toHaveBeenCalled())
    expect(tasks.mock.calls[0][0]).toBe(`/api/tasks/running?vcenter_id=${VC}&entity_moid=vm-10`)
  })

  it('「選択期間のアラーム」は、読み込みが終わるまで要求せず、期間と vCenter・対象を同じ読み込みの値で組む', async () => {
    const history = vi.fn<(url: string) => ReturnType<typeof jsonResponse>>(() => jsonResponse({ items: [], next_cursor: null, red_count: 0, yellow_count: 0 }))
    setup()
    harness.extra.set('/api/alarms/history', history)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await answer(0)
    await waitFor(() => expect(history).toHaveBeenCalledTimes(1))
    const pairs = () => history.mock.calls.map(([url]) => {
      const q = new URL(url, 'http://x').searchParams
      return `${q.get('from')}|${q.get('vcenter_id')}|${q.get('entity_moid')}`
    })
    const OTHER_VC = '22222222-2222-4222-8222-222222222222'
    expect(pairs()).toEqual([`2026-03-22T00:00:00.000Z|${VC}|vm-10`])
    // 読み込みが終わらないあいだに、期間と vCenter の違う URL へ変える
    window.history.replaceState(null, '', `/#/timeline?vcenter_id=${OTHER_VC}&from=2026-03-23T00:00:00Z&to=2026-03-23T01:00:00Z`)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(1))
    expect(history).toHaveBeenCalledTimes(1)
    // 現在のアラームなどの欄も読み込み中のことがあるので、選択期間のアラームの欄に絞る
    expect(within(document.querySelector<HTMLElement>('details.timeline-alarm-history')!)
      .getByText('読み込み中…', { selector: '.timeline-disclosure__note' })).toBeInTheDocument()
    await answer(1)
    await waitFor(() => expect(history).toHaveBeenCalledTimes(2))
    expect(pairs()[1]).toBe(`2026-03-23T00:00:00.000Z|${OTHER_VC}|null`)
    // 更新では、読み込みが終わるまで前の期間の要求を出さない
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(2))
    expect(history).toHaveBeenCalledTimes(2)
    await answer(2)
    await waitFor(() => expect(history).toHaveBeenCalledTimes(3))
    expect(pairs().every((pair) => pair === pairs()[0] || pair.includes(OTHER_VC) || pair.includes('2026-03-22'))).toBe(true)
  })

  it('アラーム区間を件数の推移グラフの下に帯で並べ、選択期間のアラームと同じ 1 回の要求を使う', async () => {
    const alarm = (id: string, name: string, overrides: Record<string, unknown> = {}) => ({
      id, vcenter_id: VC, vcenter_name: 'vc A', alarm_key: `key-${id}`, alarm_name: name, alarm_moid: `alarm-${id}`,
      entity_name: 'vm-a', entity_moid: 'vm-10', entity_type: 'VirtualMachine',
      triggered_at: '2026-03-22T00:10:00Z', last_triggered_at: '2026-03-22T00:10:00Z',
      first_seen_at: '2026-03-22T00:10:30Z', last_seen_at: '2026-03-22T00:20:00Z',
      ended_at: '2026-03-22T00:21:00Z', end_reason: 'cleared', gap_count: 0,
      max_severity: 'red', last_severity: 'red', acknowledged: false, state: 'cleared', ...overrides,
    })
    const history = vi.fn<(url: string) => ReturnType<typeof jsonResponse>>(() => jsonResponse({
      items: [alarm('a', 'VM CPU usage'), alarm('b', 'VM memory usage', { max_severity: 'yellow', last_severity: 'yellow', state: 'open', ended_at: null, end_reason: null })],
      next_cursor: 'next', red_count: 1, yellow_count: 8,
    }))
    setup()
    harness.extra.set('/api/alarms/history', history)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await answer(0)
    const alarmLanes = await screen.findByRole('region', { name: 'アラームが発生していた期間' })
    const lanes = within(alarmLanes)
    const markers = screen.getByRole('region', { name: '重要な出来事と構成変更' })
    expect(markers.compareDocumentPosition(alarmLanes) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(lanes.getByText('VM CPU usage — vm-a')).toBeInTheDocument()
    expect(lanes.getByRole('button', { name: /VM CPU usage（vm-a）、重大、発生 .*、解消/ })).toHaveClass('timeline-alarm-lane__segment--red')
    expect(lanes.getByRole('button', { name: /VM memory usage（vm-a）、警告、発生 .*、発生中/ })).toHaveClass('timeline-alarm-lane__segment--clipped-end')
    expect(history).toHaveBeenCalledTimes(1)
    const summary = screen.getByText('選択期間のアラーム', { selector: 'summary strong' }).closest('summary')!
    const details = summary.closest('details')!
    const scroll = vi.spyOn(pageScrollTarget(details), 'scrollIntoView')
    expect(details.open).toBe(false)
    const overview = within(screen.getByRole('region', { name: '件数の推移' }))
    fireEvent.click(overview.getByRole('button', { name: '選択期間のアラームを見る（9 件）' }))
    expect(details.open).toBe(true)
    expect(scroll).toHaveBeenCalledWith({ block: 'start' })
    expect(summary).toHaveFocus()
    expect(history).toHaveBeenCalledTimes(1)
    act(() => { details.open = false })
    fireEvent.click(lanes.getByRole('button', { name: 'ほか 7 件（選択期間のアラームで見る）' }))
    expect(details.open).toBe(true)
  })

  it('選択期間のアラームが 0 件ならアラームへの移動を出さない', async () => {
    setup()
    harness.extra.set('/api/alarms/history', () => alarmHistoryResponse([]))
    renderTimeline()
    await answer(0)
    const history = screen.getByText('選択期間のアラーム', { selector: 'summary strong' }).closest('details')!
    expect(await within(history).findByText(/重大 0 件・警告 0 件/)).toBeVisible()
    const overview = within(screen.getByRole('region', { name: '件数の推移' }))
    expect(overview.queryByRole('button', { name: /選択期間のアラームを見る/ })).not.toBeInTheDocument()
  })

  it('手掛かりの選択は区間 ID と一致し、本体の一覧と件数の推移グラフを保つ', async () => {
    const { history, clues } = setupAlarmClues()
    history.mockImplementation(() => alarmHistoryResponse([
      alarmInterval(OTHER_ALARM_ID, { entity_name: 'other-vm' }), alarmInterval(),
    ]))
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    renderTimeline()
    await answer(0)
    const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
    const highlights = within(screen.getByRole('region', { name: '自動で見つけた手掛かり' }))
    // 選べるアラームがあるときだけ、選び方を説明に添える
    expect(highlights.getByText(/自動で抽出します。アラームを選ぶと、その発生前後に絞った手掛かりを出します。/)).toBeInTheDocument()
    expect(picker).toHaveValue('')
    const options = within(picker).getAllByRole('option')
    expect(options.map((option) => option.textContent)).toEqual([
      '期間全体',
      `VM CPU usage — other-vm — ${formatIsoInTimeZone(ALARM_CLUES.anchor_utc, 'Asia/Tokyo')}`,
      `VM CPU usage — alarm-vm — ${formatIsoInTimeZone(ALARM_CLUES.anchor_utc, 'Asia/Tokyo')}`,
    ])
    const rows = screen.getByRole('list', { name: '出来事の一覧' })
    const overview = screen.getByRole('region', { name: '件数の推移' })
    const summaries = () => [...rows.querySelectorAll('.timeline-row__summary')].map((row) => row.outerHTML)
    const before = [summaries(), overview.innerHTML]
    expect(within(rows).getByRole('button', { name: '手掛かり: 最初の兆候' })).toBeInTheDocument()
    expect(highlights.getByText(/影響の大きい対象 vm-a/)).toBeVisible()
    fireEvent.change(picker, { target: { value: ALARM_ID } })
    const cards = await screen.findByRole('region', { name: 'アラームの手掛かり' })
    expect(screen.getByRole('tab', { name: '検知と変更（未判定）', selected: true })).toBeVisible()
    expect(cards).toHaveTextContent('VM CPU usage（alarm-vm）')
    expect(within(cards).getByRole('heading', { name: '最初の兆候' })).toBeVisible()
    expect(within(cards).getByRole('region', { name: '構成変更' })).toHaveTextContent('判定していません')
    expect(highlights.getByText(/VM CPU usage.*初出イベント 1 種類.*構成変更は未判定/)).toBeVisible()
    expect(highlights.queryByText(/影響の大きい対象 vm-a/)).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '期間全体の手掛かり' })).toBeNull()
    expect([summaries(), overview.innerHTML]).toEqual(before)
    expect(within(rows).queryByRole('button', { name: '手掛かり: 最初の兆候' })).not.toBeInTheDocument()
    expect(harness.calls).toHaveLength(1)
    expect(JSON.parse(String(clues.mock.calls[0][1]?.body))).toMatchObject({ alarm_interval_id: ALARM_ID })
    const href = within(cards).getByRole('link', { name: 'この期間と対象でタイムラインを開く' }).getAttribute('href')!
    expect(Object.fromEntries(new URLSearchParams(href.split('?')[1]))).toMatchObject({
      from: ALARM_CLUES.from_utc, to: ALARM_CLUES.to_utc,
      vcenter_id: ALARM_CLUES.vcenter_id, entity_moid: ALARM_CLUES.entity_moid,
    })
    openClueComparison()
    const comparisonCards = screen.getByRole('region', { name: 'アラームの手掛かり' })
    const fresh = within(comparisonCards).getByRole('heading', { name: '初めて出たイベント種別' }).parentElement!
    expect(fresh).toHaveTextContent('VmGuestShutdownEvent 1 件・最大スコア 75・最初')
    fireEvent.change(picker, { target: { value: '' } })
    expect(screen.getByRole('region', { name: '期間全体の手掛かり' })).toBeInTheDocument()
  })

  it('アラームの手掛かりを取得中は期間全体の候補を出さず、取得後に候補を切り替える', async () => {
    const { clues } = setupAlarmClues()
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    clues.mockImplementation(() => pending as unknown as Response)
    renderTimeline()
    await answer(0)
    const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
    expect(evidence.getByText(/最初の兆候「VmPoweredOffEvent」/)).toBeVisible()
    const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
    fireEvent.change(picker, { target: { value: ALARM_ID } })
    await waitFor(() => expect(clues).toHaveBeenCalledOnce())
    expect(evidence.queryByRole('list', { name: '裏付けとして追加する候補' })).not.toBeInTheDocument()
    expect(evidence.getByText('手掛かりを読み込むと候補が出ます。')).toBeVisible()
    await act(async () => resolve(jsonResponse({
      ...ALARM_CLUES,
      first_signal: { ...ALARM_CLUES.first_signal, ref: { event_id: 91 } },
    })))
    expect(await evidence.findByText(/最初の兆候「VmGuestShutdownEvent」.*イベント ID 91/)).toBeVisible()
    expect(evidence.queryByText(/最初の兆候「VmPoweredOffEvent」/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '期間全体の手掛かりに戻す' }))
    expect(evidence.getByText(/最初の兆候「VmPoweredOffEvent」/)).toBeVisible()
    expect(evidence.queryByText(/最初の兆候「VmGuestShutdownEvent」/)).not.toBeInTheDocument()
  })

  it('手掛かりの読み込み前と取得済みで候補がない場合を言い分ける', async () => {
    setup()
    renderTimeline()
    const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
    expect(evidence.getByText('手掛かりを読み込むと候補が出ます。')).toBeVisible()
    expect(evidence.queryByText('表示中の手掛かりに追加できる候補はありません。')).not.toBeInTheDocument()
    await answer(0, emptyViewResponse())
    expect(evidence.getByText('表示中の手掛かりに追加できる候補はありません。')).toBeVisible()
    expect(evidence.queryByText('手掛かりを読み込むと候補が出ます。')).not.toBeInTheDocument()
  })

  it('証跡のリストは行頭の点と字下げを除き、追加先のリンクを折り返せる', () => {
    const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const list = rules.find((rule) => rule.selectorText === '.timeline-evidence__list')?.style
    expect(list?.getPropertyValue('list-style')).toBe('none')
    expect(list?.getPropertyValue('padding')).toBe('0px')
    expect(list?.getPropertyValue('gap')).toBe('var(--spacing-2)')
    const link = rules.find((rule) => rule.selectorText === '.timeline-evidence__list .timeline-link')?.style
    expect(link?.getPropertyValue('white-space')).toBe('normal')
    expect(link?.getPropertyValue('overflow-wrap')).toBe('anywhere')
  })

  it('手掛かりのタブはクリックと左右の矢印・Home・End で選び、対応するパネルとフォーカスを切り替える', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const tabs = within(screen.getByRole('tablist', { name: '手掛かりの分類' }))
    const detection = tabs.getByRole('tab', { name: '検知と変更（障害 0・変更 未判定・対象 1）' })
    const comparison = tabs.getByRole('tab', { name: '初出と平常比較（1 件・一部未判定）' })
    expect(within(detection).getByText('検知と変更', { exact: true })).toBeVisible()
    expect(within(detection).getByText('障害 0・変更 未判定・対象 1', { exact: true })).toBeVisible()
    expect(within(comparison).getByText('初出と平常比較', { exact: true })).toBeVisible()
    expect(within(comparison).getByText('1 件・一部未判定', { exact: true })).toBeVisible()
    const expectSelected = (selected: HTMLElement, other: HTMLElement) => {
      expect(selected).toHaveAttribute('aria-selected', 'true')
      expect(selected).toHaveAttribute('tabindex', '0')
      expect(other).toHaveAttribute('aria-selected', 'false')
      expect(other).toHaveAttribute('tabindex', '-1')
      const panel = screen.getByRole('tabpanel', { name: selected.getAttribute('aria-label')! })
      expect(panel.id).toBe(selected.getAttribute('aria-controls'))
      expect(panel).toHaveAttribute('aria-labelledby', selected.id)
      expect(document.getElementById(other.getAttribute('aria-controls')!)).toHaveAttribute('hidden')
      expect(within(panel).getByRole('heading', {
        name: selected === detection ? '最初の兆候' : '初めて出たイベント種別',
      })).toBeVisible()
      expect(screen.queryByRole('heading', {
        name: selected === detection ? '初めて出たイベント種別' : '最初の兆候',
      })).not.toBeInTheDocument()
    }
    expectSelected(detection, comparison)
    fireEvent.click(comparison)
    expectSelected(comparison, detection)
    expect(fireEvent.keyDown(comparison, { key: 'ArrowRight' })).toBe(false)
    expectSelected(detection, comparison)
    expect(detection).toHaveFocus()
    expect(fireEvent.keyDown(detection, { key: 'ArrowLeft' })).toBe(false)
    expectSelected(comparison, detection)
    expect(comparison).toHaveFocus()
    expect(fireEvent.keyDown(comparison, { key: 'Home' })).toBe(false)
    expectSelected(detection, comparison)
    expect(detection).toHaveFocus()
    expect(fireEvent.keyDown(detection, { key: 'End' })).toBe(false)
    expectSelected(comparison, detection)
    expect(comparison).toHaveFocus()
  })

  it('期間や対象を変えて読み込んでも手掛かりのタブを保ち、URL には載せない', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const previousHash = window.location.hash
    openClueComparison()
    expect(window.location.hash).toBe(previousHash)

    fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
    loadDraft()
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    await act(async () => harness.calls[1].resolve(jsonResponse({}, 500)))
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(2, populated({ highlights: { ...populated().highlights, new_event_types: [] } }))
    expect(screen.getByRole('tab', { name: '初出と平常比較（未判定）', selected: true })).toBeVisible()
    expect(screen.getByRole('tabpanel', { name: '初出と平常比較（未判定）' })).toBeVisible()
    expect(window.location.hash).toBe('#/timeline?range=6h')

    window.history.replaceState(null, '', `/#/timeline?range=6h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(3)
    expect(harness.calls[3].body).toMatchObject({ vcenter_id: VC, entity: 'vm-a', entity_moid: 'vm-10' })
    expect(screen.getByRole('tabpanel', { name: '初出と平常比較（1 件・一部未判定）' })).toBeVisible()
  })

  it('アラームのカードと件数をタブに分け、期間全体に戻すと選択欄にフォーカスする', async () => {
    const { clues } = setupAlarmClues()
    clues.mockImplementation(() => jsonResponse({ ...ALARM_CLUES, config_changes: [CONFIG_CHANGE], config_changes_total: 4 }))
    renderTimeline()
    await answer(0)
    const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
    const returnButton = { name: '期間全体の手掛かりに戻す' }
    expect(screen.queryByRole('button', returnButton)).not.toBeInTheDocument()
    fireEvent.change(picker, { target: { value: ALARM_ID } })
    const detection = await screen.findByRole('tabpanel', { name: '検知と変更（障害 未判定・変更 4・対象 未判定）' })
    expect(within(detection).getByRole('heading', { name: '最初の兆候' })).toBeVisible()
    expect(within(detection).getByRole('region', { name: '構成変更' })).toBeVisible()
    expect(within(detection).queryByRole('heading', { name: '初めて出たイベント種別' })).not.toBeInTheDocument()

    openClueComparison()
    const comparison = screen.getByRole('tabpanel', { name: '初出と平常比較（1 件・一部未判定）' })
    expect(within(comparison).getByRole('heading', { name: '初めて出たイベント種別' })).toBeVisible()
    expect(within(comparison).queryByRole('heading', { name: '最初の兆候' })).not.toBeInTheDocument()
    expect(within(comparison).queryByRole('region', { name: '構成変更' })).not.toBeInTheDocument()
    const reset = screen.getByRole('button', returnButton)
    reset.focus()
    fireEvent.click(reset)
    expect(picker).toHaveValue('')
    expect(picker).toHaveFocus()
    expect(screen.queryByRole('button', returnButton)).not.toBeInTheDocument()
    expect(within(comparison).getByRole('region', { name: '期間全体の手掛かり' })).toBeVisible()
    expect(harness.calls).toHaveLength(1)
  })

  it('時刻順を開くと原因は未判定と示し、構成変更・最初の兆候・障害パターンを時刻で並べる', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({
      highlights: {
        ...populated().highlights,
        config_changes: [CONFIG_CHANGE],
        config_changes_total: 3,
        config_changes_truncated: true,
        detected_patterns: [{ ...DETECTED_PATTERN, first_utc: '2026-03-22T00:15:00Z', last_utc: '2026-03-22T00:17:00Z' }],
        detected_patterns_total: 2,
      },
    }))
    const detection = screen.getByRole('tabpanel', { name: '検知と変更（障害 2・変更 3・対象 1）' })
    const summary = within(detection).getByText(/^手掛かりを時刻の順に並べる/, { selector: 'summary' })
    const chronology = summary.closest('details')!
    expect(summary).toHaveTextContent('原因は判定していません')
    expect(chronology).not.toHaveAttribute('open')
    fireEvent.click(summary)
    expect(chronology).toHaveAttribute('open')
    const [change, first, pattern] = within(chronology).getAllByRole('listitem')
    expect(change).toHaveTextContent(/構成変更.*VM の構成変更/)
    expect(first).toHaveTextContent(/最初の兆候.*VmPoweredOffEvent/)
    expect(pattern).toHaveTextContent(`障害パターン${DETECTED_PATTERN.title}`)
    expect(within(chronology).getByText('障害パターンはほかに 1 件あります。')).toBeVisible()
    expect(within(chronology).getByText('構成変更はほかに 2 件あります。')).toBeVisible()
    expect(within(chronology).getByText('取得範囲の上限により、古い構成変更は省きました。')).toBeVisible()
  })

  it('障害パターンのカードの「この出来事を説明させる」は、パターン名・対象・検知の期間の前後 30 分でチャットを開く（Issue #557）', async () => {
    setup()
    const open = vi.fn()
    render(
      <ExplainInChatContext.Provider value={open}>
        <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} /></TimeZoneProvider></ThemeProvider>
      </ExplainInChatContext.Provider>,
    )
    await answer(0, populated({
      highlights: {
        ...populated().highlights,
        detected_patterns: [{ ...DETECTED_PATTERN, first_utc: '2026-03-22T00:15:00Z', last_utc: '2026-03-22T00:17:00Z' }],
        detected_patterns_total: 1,
      },
    }))
    const card = within(screen.getByRole('region', { name: '検知した障害パターン' })).getByText(DETECTED_PATTERN.title).closest('li')!
    const button = within(card).getByRole('button', { name: /^ホストの切断の繰り返し・esx-pattern（.+）をチャットで説明させる$/ })
    expect(button).toHaveTextContent('この出来事を説明させる')
    expect(button).toHaveAccessibleDescription(expect.stringContaining('esx-pattern'))
    fireEvent.click(button)
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff).toMatchObject({ from: '2026-03-21T23:45:00.000Z', to: '2026-03-22T00:47:00.000Z', vcenterId: VC, origin: 'explain' })
    expect(handoff.draft).toContain(`- 種類: 障害パターン\n- 種別: ${DETECTED_PATTERN.title}\n- 対象: esx-pattern`)
    // パターンの説明文は入れない
    expect(handoff.draft).not.toContain(DETECTED_PATTERN.description)
  })

  it.each([
    ['登録の上限のときの下書き', 'MARK-p1.example.local', 'draftWithoutEntity'],
    ['サーバーが断る名前のときの下書き', 'MARK-p1__LM_ENTITY_001__', 'draft'],
  ] as const)('障害パターンの対象の名前を入れられないとき、%sのどの欄にも名前が残らない（Issue #557）', async (_label, name, key) => {
    setup()
    const open = vi.fn()
    render(
      <ExplainInChatContext.Provider value={open}>
        <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} /></TimeZoneProvider></ThemeProvider>
      </ExplainInChatContext.Provider>,
    )
    await answer(0, populated({
      highlights: {
        ...populated().highlights,
        detected_patterns: [{ ...DETECTED_PATTERN, entity_name: name, description: `${name} の説明` }],
        detected_patterns_total: 1,
      },
    }))
    const card = within(screen.getByRole('region', { name: '検知した障害パターン' })).getByText(DETECTED_PATTERN.title).closest('li')!
    fireEvent.click(within(card).getByRole('button', { name: /をチャットで説明させる$/ }))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff[key]).toBeDefined()
    expect(handoff[key]).not.toContain('MARK-p1')
  })

  it('障害パターンの対象の名前が無いときは、カードに出る moid を下書きに入れない（Issue #557）', async () => {
    setup()
    const open = vi.fn()
    render(
      <ExplainInChatContext.Provider value={open}>
        <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} /></TimeZoneProvider></ThemeProvider>
      </ExplainInChatContext.Provider>,
    )
    await answer(0, populated({
      highlights: {
        ...populated().highlights,
        detected_patterns: [{ ...DETECTED_PATTERN, entity_name: '' }],
        detected_patterns_total: 1,
      },
    }))
    const card = within(screen.getByRole('region', { name: '検知した障害パターン' })).getByText(DETECTED_PATTERN.title).closest('li')!
    fireEvent.click(within(card).getByRole('button', { name: /^ホストの切断の繰り返し（.+）をチャットで説明させる$/ }))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff.draft).not.toContain('- 対象:')
    expect(handoff.draft).not.toContain('host-10')
  })

  it('取得した手掛かりが 0 件のとき、判定済みと未判定を区別する', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: { first_signal: null, config_changes: [], new_log_patterns: null } }))
    const detection = screen.getByRole('tabpanel', { name: '検知と変更（障害 0・変更 0・対象 0）' })
    expect(within(detection).getByText('判定しましたが、この期間に障害パターンは検知されませんでした。')).toBeVisible()
    expect(within(detection).getByRole('region', { name: '構成変更' })).toHaveTextContent('この期間に構成変更はありません（判定済み）')
    expect(within(detection).getByText('取得できた範囲を判定しましたが、最初の兆候はありません。')).toBeVisible()
    fireEvent.click(within(detection).getByText(/^手掛かりを時刻の順に並べる/, { selector: 'summary' }))
    expect(within(detection).getByText('この範囲に並べる手掛かりはありません。')).toBeVisible()
    openClueComparison()
    const comparison = screen.getByRole('tabpanel', { name: '初出と平常比較（未判定）' })
    expect(within(comparison).getByText('判定しましたが、この期間に初出のイベント種別はありません。')).toBeVisible()
    expect(within(within(comparison).getByRole('region', { name: '初めて警告以上で出たログの型' }))
      .getByText('判定していません')).toBeVisible()
  })

  it.each([
    { omitted: ['apd-timeout'], changes: [], patternCount: '未判定', changeCount: '0' },
    { omitted: [], changes: null, patternCount: '0', changeCount: '未判定' },
  ])('時刻順の空表示を判定済みと区別する（障害 $patternCount・変更 $changeCount）', async ({
    omitted, changes, patternCount, changeCount,
  }) => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: { first_signal: null, omitted_patterns: omitted, config_changes: changes } }))
    const detection = within(screen.getByRole('tabpanel', { name: `検知と変更（障害 ${patternCount}・変更 ${changeCount}・対象 0）` }))
    if (omitted.length) expect(detection.getByText(/判定しなかったパターンがあります/)).toBeVisible()
    if (changes === null) expect(within(detection.getByRole('region', { name: '構成変更' })).getByText('判定していません')).toBeVisible()
    const summary = detection.getByText(/^手掛かりを時刻の順に並べる/, { selector: 'summary' })
    fireEvent.click(summary)
    expect(within(summary.closest('details')!).getByText('並べられる手掛かりはありません。未判定の項目があります。')).toBeVisible()
  })

  it('時刻の記録がない構成変更も時刻順の末尾に表示する', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      config_changes: [{ ...CONFIG_CHANGE, first_utc: '' }],
      config_changes_total: 1,
    } }))
    const summary = screen.getByText(/^手掛かりを時刻の順に並べる/, { selector: 'summary' })
    fireEvent.click(summary)
    const entries = within(summary.closest('details')!).getAllByRole('listitem')
    expect(entries[0]).toHaveTextContent('最初の兆候')
    expect(entries.at(-1)).toHaveTextContent('時刻の記録なし・構成変更')
  })

  it('時刻順の一覧に、件数が分からなくても取得範囲の上限で省いた構成変更を知らせる', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      config_changes: [CONFIG_CHANGE],
      config_changes_total: 1,
      config_changes_truncated: true,
    } }))
    const summary = screen.getByText(/^手掛かりを時刻の順に並べる/, { selector: 'summary' })
    fireEvent.click(summary)
    const chronology = within(summary.closest('details')!)
    expect(chronology.getByText('取得範囲の上限により、古い構成変更は省きました。')).toBeVisible()
    expect(chronology.queryByText(/構成変更はほかに/)).not.toBeInTheDocument()
  })

  it('手掛かりのタブを同じ高さに並べ、件数を小さくしてタブ名の下に表示する', () => {
    const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const ruleFor = (selector: string) => rules.find((rule) => rule.selectorText === selector)?.style
    expect(ruleFor('.timeline-highlights__tabs')?.display).toBe('grid')
    expect(ruleFor(".timeline-highlights__tabs [role='tab']")?.flexDirection).toBe('column')
    expect(ruleFor('.timeline-highlights__tab-count')?.fontSize).toBe('var(--font-size-caption2)')
  })

  it('イベント・指標・ログを種別に選んでいないときは未取得と表示する', async () => {
    window.history.replaceState(null, '', '/#/timeline?range=1h&sources=alert')
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    const detection = within(screen.getByRole('tabpanel', { name: '検知と変更（障害 未取得・変更 未取得・対象 0）' }))
    expect(detection.getByText('イベントは取得していません（調査条件の種別で選んでいません）。')).toBeVisible()
    openClueComparison()
    const comparison = within(screen.getByRole('tabpanel', { name: '初出と平常比較（未判定）' }))
    for (const source of ['イベント', '指標', 'ログ']) {
      expect(comparison.getByText(`${source}は取得していません（調査条件の種別で選んでいません）。`)).toBeVisible()
    }
  })

  it('初出と平常比較をすべて判定した場合は該当なしを 0 件と表示する', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: {
      new_log_patterns: [],
      baseline_status: 'ok',
      unusual_event_types: [],
      unusual_metrics: [],
      unusual_log_hosts: [],
    } }))
    openClueComparison()
    expect(screen.getByRole('tabpanel', { name: '初出と平常比較（0 件）' })).toBeVisible()
  })

  it('対象名がなくログを取得できないときは、初出と平常比較の件数から外す', async () => {
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity_moid=vm-10`)
    setup()
    renderTimeline()
    await answer(0, populated({
      highlights: {
        ...populated().highlights,
        new_log_patterns: [NEW_LOG_PATTERN_EXAMPLE],
        new_log_patterns_total: 4,
        baseline_status: 'ok',
        unusual_log_hosts: [],
        unusual_log_hosts_total: 2,
      },
    }))
    openClueComparison()
    const comparison = screen.getByRole('tabpanel', { name: '初出と平常比較（1 件・一部未判定）' })
    expect(within(comparison).getByText('ログは取得していません（対象名がないため）。')).toBeVisible()
    expect(within(comparison).queryByRole('region', { name: '初めて警告以上で出たログの型' })).not.toBeInTheDocument()
    expect(within(comparison).queryByRole('region', { name: 'エラーログが多いホスト' })).not.toBeInTheDocument()
  })

  it('moid だけでも、ホストの対応でログを絞れたときは注記を出さず、ログのカードを出す（Issue #569）', async () => {
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity_moid=host-1`)
    setup()
    renderTimeline()
    await answer(0, populated({
      log_scope: 'linked',
      highlights: {
        ...populated().highlights,
        new_log_patterns: [NEW_LOG_PATTERN_EXAMPLE], new_log_patterns_total: 1,
        baseline_status: 'ok', unusual_log_hosts: [], unusual_log_hosts_total: 0,
      },
    }))
    openClueComparison()
    expect(screen.getByRole('region', { name: '初めて警告以上で出たログの型' })).toBeVisible()
    expect(screen.getByRole('region', { name: 'エラーログが多いホスト' })).toBeVisible()
    expect(document.body).not.toHaveTextContent(/集計していません|取得していません/)
  })

  it('ログだけを選んで取得できなかったときは、影響の大きい対象と最初の兆候を 0 件扱いしない', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&sources=log')
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    const detection = within(screen.getByRole('tabpanel', { name: '検知と変更（障害 未取得・変更 未取得・対象 未取得）' }))
    expect(detection.getByText('ログは取得していません（対象名がないため）。')).toBeVisible()
    expect(detection.queryByText(/取得できた範囲を判定しましたが、最初の兆候はありません/)).not.toBeInTheDocument()
  })

  it('アラームの手掛かりを表示中も、調査資料は本体の読み込み条件で出力する', async () => {
    setupAlarmClues()
    const exportRequest = vi.fn<(url: string, init?: RequestInit) => Response>(() => jsonResponse({ detail: '失敗' }, 422))
    harness.extra.set('/api/incident-timeline/export?', exportRequest)
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    fireEvent.click(mainExport().getByRole('button', markdownExport))
    await waitFor(() => expect(exportRequest).toHaveBeenCalledTimes(1))
    expect(JSON.parse(String(exportRequest.mock.calls[0][1]?.body))).toEqual(harness.calls[0].body)
  })

  it('期間全体の手掛かりが空でも、帯から手掛かりの見出しへ移り選択欄にフォーカスできる', async () => {
    const { clues } = setupAlarmClues()
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&sources=alert')
    renderTimeline()
    await answer(0, populated({ highlights: {} }))
    const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
    const heading = screen.getByRole('heading', { level: 3, name: '自動で見つけた手掛かり' })
    expect(picker).toBeVisible()
    expect(heading).toHaveAttribute('tabindex', '-1')
    const scroll = vi.spyOn(pageScrollTarget(heading), 'scrollIntoView')
    const lane = await screen.findByRole('button', { name: /VM CPU usage.*押すと自動で見つけた手掛かりの対象にします/ })
    expect(lane).toHaveAttribute('title', expect.stringContaining('押すと自動で見つけた手掛かりの対象にします'))
    act(() => lane.focus())
    fireEvent.click(lane)
    expect(scroll).toHaveBeenCalledWith({ block: 'start' })
    expect(picker).toHaveFocus()
    expect(picker).toHaveValue(ALARM_ID)
    expect(within(lane.closest('section')!).getByText(/押すと自動で見つけた手掛かりの対象にします/)).toBeVisible()
    await waitFor(() => expect(clues).toHaveBeenCalledTimes(1))
  })

  it('帯の自動更新で同じ区間を取り直しても、選択中の短い窓は再取得しない', async () => {
    const { history, clues } = setupAlarmClues()
    history.mockImplementationOnce(() => alarmHistoryResponse())
      .mockImplementation(() => alarmHistoryResponse([alarmInterval(ALARM_ID, { acknowledged: true })]))
    clues.mockImplementation(() => jsonResponse({ ...ALARM_CLUES, to_utc: '2026-03-22T00:21:00Z' }))
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    await act(async () => vi.advanceTimersByTimeAsync(5 * 60_000))
    await waitFor(() => expect(history).toHaveBeenCalledTimes(2))
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    expect(clues).toHaveBeenCalledTimes(1)
  })

  it('タブから離れて戻っても、同じアラームの選択と結果を保つ', async () => {
    const { history, clues } = setupAlarmClues()
    clues.mockImplementation(() => jsonResponse({ ...ALARM_CLUES, to_utc: '2026-03-22T00:21:00Z' }))
    const { rerender } = renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    const showTab = (active: boolean) => rerender(
      <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} active={active} /></TimeZoneProvider></ThemeProvider>,
    )
    window.history.replaceState(null, '', '/#/settings/vcenters')
    showTab(false)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    showTab(true)
    await waitFor(() => expect(history).toHaveBeenCalledTimes(2))
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    expect(screen.getByRole('region', { name: 'アラームの手掛かり' })).toBeInTheDocument()
    expect(clues).toHaveBeenCalledTimes(1)
  })

  it('帯の 2 回目の自動更新が 500 でも、選択と手掛かりを保つ', async () => {
    const { history, clues } = setupAlarmClues()
    history.mockImplementationOnce(() => alarmHistoryResponse())
      .mockImplementationOnce(() => jsonResponse({}, 500))
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    await act(async () => vi.advanceTimersByTimeAsync(5 * 60_000))
    // 取り直しの失敗では前の結果を残し、失敗の文を添える（Issue #553 の PR C で変えた挙動）
    expect(await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)).toBeInTheDocument()
    expect(history).toHaveBeenCalledTimes(2)
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    expect(screen.getByRole('region', { name: 'アラームの手掛かり' })).toBeInTheDocument()
    expect(clues).toHaveBeenCalledTimes(1)
  })

  // Issue #553 の PR C から、同じ範囲の取り直しの失敗では前の候補を残す。選択欄は消えず、選択欄にフォーカスする
  // （改修の前は候補が消え、見出しにフォーカスしていた）
  it('アラーム候補の更新失敗中に期間全体へ戻すと、残した候補の選択欄にフォーカスする', async () => {
    const { history } = setupAlarmClues()
    history.mockImplementationOnce(() => alarmHistoryResponse()).mockImplementation(() => jsonResponse({}, 500))
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    await act(async () => vi.advanceTimersByTimeAsync(5 * 60_000))
    await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)
    const reset = screen.getByRole('button', { name: '期間全体の手掛かりに戻す' })
    reset.focus()
    fireEvent.click(reset)
    expect(screen.getByRole('region', { name: '期間全体の手掛かり' })).toBeVisible()
    expect(alarmPicker()).toHaveValue('')
    expect(alarmPicker()).toHaveFocus()
  })

  it('直近 1 時間を更新して期間がずれても、同じアラームの選択を保つ', async () => {
    const { clues } = setupAlarmClues()
    const fetchWithMocks = globalThis.fetch
    let finishHistory!: (response: Response) => void
    const pendingHistory = vi.fn<typeof fetch>(() => new Promise((resolve) => { finishHistory = resolve }))
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      return url.startsWith('/api/alarms/history?') && url.includes('00%3A03')
        ? pendingHistory(input, init)
        : fetchWithMocks(input, init)
    }))
    window.history.replaceState(null, '', '/#/timeline?range=1h')
    vi.setSystemTime(new Date('2026-03-22T01:00:00Z'))
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    vi.setSystemTime(new Date('2026-03-22T01:03:00Z'))
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    await answer(1, populated({ from_utc: '2026-03-22T00:03:00Z', to_utc: '2026-03-22T01:03:00Z' }))
    expect(harness.calls[1].body.from).toBe('2026-03-22T00:03:00.000Z')
    await waitFor(() => expect(pendingHistory).toHaveBeenCalledTimes(1))
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    await act(async () => finishHistory(alarmHistoryResponse()))
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    expect(screen.getByRole('region', { name: 'アラームの手掛かり' })).toBeInTheDocument()
    expect(clues).toHaveBeenCalledTimes(1)
  })

  it('アラームの最初の兆候を起点にしても、選択と手掛かりを保つ', async () => {
    const { clues } = setupAlarmClues()
    const anchor = '2026-03-22T00:05:00Z'
    clues.mockImplementation(() => jsonResponse({
      ...ALARM_CLUES, first_signal: { ...ALARM_CLUES.first_signal, timestamp_utc: anchor },
    }))
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    const cards = within(await screen.findByRole('region', { name: 'アラームの手掛かり' }))
    fireEvent.click(cards.getByRole('button', { name: 'ここを起点にする' }))
    await answer(1, populated({ anchor_utc: anchor }))
    expect(harness.calls[1].body.anchor).toBe('2026-03-22T00:05:00.000Z')
    expect(alarmPicker()).toHaveValue(ALARM_ID)
    expect(screen.getByRole('region', { name: 'アラームの手掛かり' })).toBeInTheDocument()
    expect(clues).toHaveBeenCalledTimes(1)
  })

  it('選んだ区間が 1 ページ目から消えたら期間全体に戻す', async () => {
    const { history, clues } = setupAlarmClues()
    history.mockImplementationOnce(() => alarmHistoryResponse())
      .mockImplementation(() => alarmHistoryResponse([alarmInterval(OTHER_ALARM_ID)]))
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    await act(async () => vi.advanceTimersByTimeAsync(5 * 60_000))
    await waitFor(() => expect(history).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(alarmPicker()).toHaveValue(''))
    expect(screen.getByRole('region', { name: '期間全体の手掛かり' })).toBeInTheDocument()
    history.mockImplementation(() => alarmHistoryResponse())
    await act(async () => vi.advanceTimersByTimeAsync(5 * 60_000))
    await waitFor(() => expect(within(alarmPicker()).getByRole('option', { name: /VM CPU usage/ })).toHaveValue(ALARM_ID))
    expect(alarmPicker()).toHaveValue('')
    expect(clues).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['min_score=40', 'min_score', 40],
    ['sources=event', 'sources', ['event']],
    ['cpu_threshold=90', 'metric_threshold_cpu_pct', 90],
    ['memory_threshold=70.5', 'metric_threshold_memory_pct', 70.5],
  ])('条件 %s の変更で同じ区間が残っていても期間全体に戻す', async (query, field, value) => {
    const { clues } = setupAlarmClues()
    renderTimeline()
    await answer(0)
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&' + query)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(1)
    expect(harness.calls[1].body[field]).toEqual(value)
    expect(alarmPicker()).toHaveValue('')
    expect(screen.getByRole('region', { name: '期間全体の手掛かり' })).toBeInTheDocument()
    expect(clues).toHaveBeenCalledTimes(1)
  })

  it('手掛かりの 503 を伝え、再読み込みでだけ取得する', async () => {
    const { clues } = setupAlarmClues()
    clues.mockImplementationOnce(() => jsonResponse({}, 503, { 'Retry-After': '1' }))
    renderTimeline()
    await answer(0)
    const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
    expect(picker).toBeVisible()
    fireEvent.change(picker, { target: { value: ALARM_ID } })
    expect(await screen.findByText(/サーバが混み合っています/)).toBeVisible()
    const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
    expect(evidence.getByText('サーバが混み合っているため、候補を出せません。')).toBeVisible()
    expect(evidence.queryByRole('list', { name: '裏付けとして追加する候補' })).not.toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '検知と変更', selected: true })).toBeVisible()
    expect(screen.getByRole('button', { name: '期間全体の手掛かりに戻す' })).toBeVisible()
    await act(async () => vi.advanceTimersByTimeAsync(10_000))
    expect(clues).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: '手掛かりを再読み込み' }))
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    expect(evidence.queryByText('サーバが混み合っているため、候補を出せません。')).not.toBeInTheDocument()
    expect(clues).toHaveBeenCalledTimes(2)
    expect(harness.calls).toHaveLength(1)
  })

  it('アラームの手掛かりの取得に失敗したため裏付け候補を出せないと伝える', async () => {
    const { clues } = setupAlarmClues()
    clues.mockImplementationOnce(() => jsonResponse({}, 500))
    renderTimeline()
    await answer(0)
    const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
    expect(evidence.getByRole('list', { name: '裏付けとして追加する候補' })).toBeVisible()
    const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
    fireEvent.change(picker, { target: { value: ALARM_ID } })
    expect(await evidence.findByText('手掛かりを読み込めなかったため、候補を出せません。')).toBeVisible()
    expect(evidence.queryByRole('list', { name: '裏付けとして追加する候補' })).not.toBeInTheDocument()
    fireEvent.change(picker, { target: { value: '' } })
    expect(evidence.getByRole('list', { name: '裏付けとして追加する候補' })).toBeVisible()
  })

  function markerResponse() {
    const response = populated()
    const [event, first, info] = response.items
    const middle = { ...first, id: 'alert:3', timestamp_utc: '2026-03-22T00:32:00Z', title: 'CPU 高負荷: 継続', level: 'error' }
    const last = { ...first, id: 'alert:4', timestamp_utc: '2026-03-22T00:34:00Z', title: 'CPU 高負荷: 再発', level: 'warning', count: 4 }
    // 別種のマーカーも同じ時間帯に置き、選んだマーカーの ID だけが対象になることを確かめる。
    return { ...response, total_items: 5, items: [{ ...event, timestamp_utc: first.timestamp_utc }, first, middle, last, info] }
  }

  const markerRange = ['2026-03-22T00:20:00Z', '2026-03-22T00:40:00Z']
    .map((time) => formatIsoInTimeZone(time, 'UTC')).join(' ～ ')
  const overviewMarker = (name: RegExp) => within(screen.getByRole('region', { name: '重要な出来事と構成変更' }))
    .getByRole('button', { name })
  const highlightNotice = () => screen.queryByText(/行を強調しています/)
  const highlights = () => within(screen.getByRole('list', { name: '出来事の一覧' }))
    .getAllByRole('listitem').filter((row) => row.classList.contains('timeline-row--highlighted'))
  const itemFilterGroup = () => screen.getByRole('group', { name: '出来事の一覧の絞り込み' })
  const itemFilterButton = (name: string) => within(itemFilterGroup()).getByRole('button', { name, exact: true })
  const filteredRows = () => within(screen.getByRole('list', { name: '出来事の一覧' })).getAllByRole('listitem')
  const configItem = {
    ...VIEW_RESPONSE_EXAMPLE.items[0],
    id: 'event:99',
    timestamp_utc: '2026-03-22T00:55:00Z',
    end_utc: null,
    title: '構成を変更したイベント',
    level: 'info',
    count: 1,
    config_change_kind: 'vm_reconfigure',
  }

  it('出来事の一覧だけを絞り、各ボタンの行数と押した状態を表示する', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ items: [...populated().items, configItem] }))
    const hash = location.hash
    const all = itemFilterButton('すべて（4）')
    const notable = itemFilterButton('重大・エラー・警告（3）')
    const config = itemFilterButton('構成変更（1）')
    expect(all).toHaveAttribute('aria-pressed', 'true')
    expect(all).toHaveClass('btn--filled')
    expect(notable).toHaveAttribute('aria-pressed', 'false')
    expect(config).toHaveAttribute('aria-pressed', 'false')
    expect(filteredRows()).toHaveLength(4)
    const items = within(screen.getByRole('region', { name: '出来事の一覧' }))
    const description = items.getByText(/^イベント・アラート・メトリクスの超過・ログを時刻順に並べます/)
    expect(items.getByRole('heading', { name: '出来事の一覧' }).compareDocumentPosition(description))
      .toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(description.compareDocumentPosition(itemFilterGroup())).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(itemFilterGroup().compareDocumentPosition(items.getByRole('list'))).toBe(Node.DOCUMENT_POSITION_FOLLOWING)

    fireEvent.click(notable)
    expect(all).toHaveAttribute('aria-pressed', 'false')
    expect(all).toHaveClass('btn--gray')
    expect(notable).toHaveAttribute('aria-pressed', 'true')
    expect(notable).toHaveClass('btn--filled')
    expect(filteredRows()).toHaveLength(3)
    expect(filteredRows().map((row) => row.dataset.itemId)).toEqual(['event:99', 'alert:2', 'event:1'])

    fireEvent.click(config)
    expect(notable).toHaveAttribute('aria-pressed', 'false')
    expect(config).toHaveAttribute('aria-pressed', 'true')
    expect(filteredRows()).toHaveLength(1)
    expect(filteredRows()[0]).toHaveTextContent(configItem.title)
    expect(overviewMarker(/^アラート 1 件/)).toBeInTheDocument()

    fireEvent.click(all)
    expect(all).toHaveAttribute('aria-pressed', 'true')
    expect(filteredRows()).toHaveLength(4)
    expect(harness.calls).toHaveLength(1)
    expect(location.hash).toBe(hash)
  })

  it('一覧の絞り込みのボタンと注記は、列数によらず折り返せる', () => {
    const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    for (const selector of ['.timeline-items__filters', '.timeline-items__filter-buttons']) {
      const layout = rules.find((rule) => rule.selectorText.split(',').map((part) => part.trim()).includes(selector)
        && rule.style.display === 'flex')
      expect(layout?.style.flexWrap).toBe('wrap')
    }
  })

  it('条件の読み直しをまたいで選んだ絞り込みを保ち、表示中の結果の取得種別を使う', async () => {
    setup()
    renderTimeline()
    await answer(0)
    fireEvent.click(itemFilterButton('重大・エラー・警告（2）'))
    expect(itemFilterGroup()).not.toHaveAccessibleDescription()
    fireEvent.click(screen.getByRole('checkbox', { name: 'ログ' }))
    loadDraft()
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(itemFilterGroup()).not.toHaveAccessibleDescription()

    await answer(1, populated({ items: populated().items.slice(1) }))
    expect(itemFilterButton('重大・エラー・警告（1）')).toHaveAttribute('aria-pressed', 'true')
    expect(filteredRows()).toHaveLength(1)
    expect(filteredRows()[0]).toHaveTextContent('CPU 高負荷: 発火')
    expect(screen.getByText('（ログは不明）')).toBeVisible()
    expect(itemFilterGroup()).toHaveAccessibleDescription('（ログは不明）')
  })

  it('一覧から省いたメトリクスも、取得した種別の 0 行と区別する', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ omitted_sources: [{ source: 'metric', reason: 'limit' }] }))
    expect(itemFilterButton('すべて（0）')).toHaveAttribute('aria-pressed', 'true')
    expect(itemFilterGroup()).toHaveAccessibleDescription('（メトリクスは不明）')
  })

  it('行のある一覧を 0 行に絞ったときは解除でき、すべてのボタンにフォーカスする', async () => {
    setup()
    renderTimeline()
    await answer(0)
    fireEvent.click(itemFilterButton('構成変更（0）'))
    expect(itemFilterButton('構成変更（0）')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()
    expect(screen.getByText('この絞り込みに該当する行はありません。')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '絞り込みを解除（すべて）' }))
    const all = itemFilterButton('すべて（3）')
    expect(all).toHaveAttribute('aria-pressed', 'true')
    expect(all).toHaveFocus()
    expect(screen.queryByRole('button', { name: '絞り込みを解除（すべて）' })).not.toBeInTheDocument()
    expect(filteredRows()).toHaveLength(3)
  })

  it.each([
    ['/#/timeline', 'この期間に出来事はありません。', '期間を広げる'],
    [FIXED_IMPACT_HASH, /^ログは集計していません。/, '調査条件へ移動'],
  ])('元の一覧が 0 行なら絞り込みを変えても空の理由と操作を残す（%s）', async (hash, reason, action) => {
    window.history.replaceState(null, '', hash)
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    const config = itemFilterButton('構成変更（0）')
    fireEvent.click(config)
    expect(config).toHaveAttribute('aria-pressed', 'true')
    const items = within(screen.getByRole('region', { name: '出来事の一覧' }))
    expect(items.getByText(reason)).toBeVisible()
    expect(items.getByRole('button', { name: action })).toBeVisible()
    expect(items.queryByRole('button', { name: '絞り込みを解除（すべて）' })).not.toBeInTheDocument()
    expect(items.queryByText('この絞り込みに該当する行はありません。')).not.toBeInTheDocument()
  })

  it('絞り込みで隠れた行のマーカーを押すと、すべてに戻して強調した先頭行へフォーカスする', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    await answer(0, { ...response, items: [...response.items, configItem] })
    fireEvent.change(screen.getByRole('combobox', { name: '並び順' }), { target: { value: 'asc' } })
    fireEvent.click(itemFilterButton('構成変更（1）'))
    expect(filteredRows()).toHaveLength(1)
    fireEvent.click(overviewMarker(/^構成変更 1 件/))
    expect(itemFilterButton('構成変更（1）')).toHaveAttribute('aria-pressed', 'true')
    expect(await rowButton(/構成を変更したイベント/)).toHaveFocus()

    // 一覧を残したまま絞り込みを切り替えたあとも、新しい移動がフォーカスを移す。
    fireEvent.click(itemFilterButton('すべて（6）'))
    const config = itemFilterButton('構成変更（1）')
    config.focus()
    fireEvent.click(config)
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(itemFilterButton('すべて（6）')).toHaveAttribute('aria-pressed', 'true')
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['alert:2', 'alert:3', 'alert:4'])
    const first = await rowButton(/CPU 高負荷: 発火/)
    expect(first).toHaveFocus()
    expect(first).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(itemFilterButton('構成変更（1）'))
    expect(highlightNotice()).not.toBeInTheDocument()
    fireEvent.click(itemFilterButton('すべて（6）'))
    expect(highlights()).toHaveLength(3)
  })

  it.each([
    ['重大・エラー・警告（2）', ['alert:2', 'event:1']],
    ['構成変更（0）', []],
  ])('起点付近へ移動するときは、隠れた最寄り行を表示して開きフォーカスする（%s）', async (filter, ids) => {
    setup()
    renderTimeline()
    await answer(0, populated({ anchor_utc: '2026-03-22T00:50:00Z' }))
    fireEvent.click(itemFilterButton(filter))
    if (ids.length) expect(filteredRows().map((row) => row.dataset.itemId)).toEqual(ids)
    else expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()

    fireEvent.click(within(investigationSteps()).getByRole('button', { name: '起点付近へ移動' }))
    expect(itemFilterButton('すべて（3）')).toHaveAttribute('aria-pressed', 'true')
    const nearest = await rowButton(/起点に最も近い.*UserLoginSessionEvent/)
    expect(nearest).toHaveAttribute('aria-expanded', 'true')
    expect(nearest).toHaveFocus()
  })

  it.each(['すべてに戻す', '強調を解除'])('強調した行がすべて隠れても帯で「%s」を使える', async (action) => {
    setup()
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)

    fireEvent.click(itemFilterButton('構成変更（0）'))
    const status = screen.getByRole('status', { name: 'マーカーの強調' })
    const banner = status.parentElement!
    expect(banner).toHaveAttribute('data-workbench-sticky')
    expect(status).toHaveTextContent('絞り込みで 3 行を隠しています')
    expect(within(banner).queryByRole('button', { name: '次の行' })).not.toBeInTheDocument()
    fireEvent.click(within(banner).getByRole('button', { name: action }))

    if (action === 'すべてに戻す') {
      const all = itemFilterButton('すべて（5）')
      expect(all).toHaveAttribute('aria-pressed', 'true')
      expect(all).toHaveFocus()
      expect(highlights()).toHaveLength(3)
      expect(status).toHaveTextContent('3 行を強調しています')
    } else {
      expect(itemFilterButton('構成変更（0）')).toHaveAttribute('aria-pressed', 'true')
      expect(banner).not.toHaveAttribute('data-workbench-sticky')
      fireEvent.click(itemFilterButton('すべて（5）'))
      expect(highlights()).toHaveLength(0)
    }
    expect(status).not.toHaveTextContent('絞り込みで')
  })

  it('再取得で空になった一覧に行が戻っても、前の移動で調査条件からフォーカスを奪わない', async () => {
    setup()
    renderTimeline()
    const response = populated({ items: [...populated().items, configItem], anchor_utc: configItem.timestamp_utc })
    await answer(0, response)
    fireEvent.click(itemFilterButton('構成変更（1）'))
    const jump = within(investigationSteps()).getByRole('button', { name: '起点付近へ移動' })
    fireEvent.click(jump)
    expect(await rowButton(/構成を変更したイベント/)).toHaveFocus()

    const logs = screen.getByRole('checkbox', { name: 'ログ' })
    logs.focus()
    fireEvent.click(logs)
    loadDraft()
    await answer(1, populated())
    expect(itemFilterButton('構成変更（0）')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()
    fireEvent.click(logs)
    loadDraft()
    await answer(2, response)

    expect(itemFilterButton('構成変更（1）')).toHaveAttribute('aria-pressed', 'true')
    const row = await rowButton(/構成を変更したイベント/)
    expect(logs).toHaveFocus()
    fireEvent.click(within(investigationSteps()).getByRole('button', { name: '起点付近へ移動' }))
    expect(row).toHaveFocus()
  })

  it('最初の兆候から一覧へ移るときも、隠れた行を表示して開きフォーカスする', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ items: [...populated().items, configItem] }))
    fireEvent.click(itemFilterButton('構成変更（1）'))
    expect(filteredRows()).toHaveLength(1)

    const clues = within(screen.getByRole('region', { name: '自動で見つけた手掛かり' }))
    fireEvent.click(clues.getByRole('button', { name: /^一覧の行へ移動.*VmPoweredOffEvent/ }))
    expect(itemFilterButton('すべて（4）')).toHaveAttribute('aria-pressed', 'true')
    const signal = await rowButton(/VmPoweredOffEvent/)
    expect(signal).toHaveAttribute('aria-expanded', 'true')
    expect(signal).toHaveFocus()
    expect(signal.closest('li')).toHaveClass('timeline-row--highlighted')
  })

  it('手掛かりから複数行を強調し、別タブに移っていても元のカードに戻る', async () => {
    setup()
    renderTimeline()
    const response = populated()
    await answer(0, populated({ highlights: { ...response.highlights, config_changes: [CONFIG_CHANGE] } }))
    fireEvent.change(screen.getByRole('combobox', { name: '並び順' }), { target: { value: 'asc' } })
    fireEvent.click(itemFilterButton('重大・エラー・警告（2）'))
    const changes = screen.getByRole('region', { name: '構成変更' })
    fireEvent.click(within(changes).getByRole('button', { name: /^一覧の該当行を強調（2 行）/ }))
    expect(itemFilterButton('すべて（3）')).toHaveAttribute('aria-pressed', 'true')
    expect(await rowButton(/VmPoweredOffEvent/)).toHaveFocus()
    expect(highlights().map((row) => row.dataset.itemId).sort()).toEqual(['event:1', 'event:3'])
    expect(screen.getByRole('status', { name: '手掛かりの強調' })).toHaveTextContent('構成変更 の 2 行を強調しています')
    for (const row of highlights()) {
      expect(within(row).getByRole('button', { name: /VmPoweredOffEvent|UserLoginSessionEvent/ })).toHaveAttribute('aria-expanded', 'false')
    }

    openClueComparison()
    expect(screen.queryByRole('region', { name: '構成変更' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
    expect(screen.getByRole('tab', { name: /^検知と変更/ })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByText('VM の構成変更', { selector: 'strong' }).closest('li')).toHaveFocus()
  })

  it('元のカードが同じ条件での読み直しで消えたら手掛かりの見出しに戻る', async () => {
    setup()
    renderTimeline()
    const response = populated()
    await answer(0, response)
    const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
    fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, populated({ highlights: { ...response.highlights, first_signal: null } }))
    expect(highlights()).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
    expect(screen.getByRole('heading', { name: '自動で見つけた手掛かり' })).toHaveFocus()
  })

  it('2 列で手掛かりに戻るとカードの列をスクロールし、ページ側は列の上端に合わせる', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1280)
      setup()
      renderTimeline()
      const response = populated()
      await answer(0, populated({ highlights: { ...response.highlights, config_changes: [CONFIG_CHANGE] } }))
      const left = screen.getByRole('region', { name: '手掛かりと影響' })
      const card = screen.getByText('VM の構成変更', { selector: 'strong' }).closest('li')!
      Object.defineProperties(left, {
        clientHeight: { value: 600 },
        scrollHeight: { value: 1800 },
      })
      left.scrollTop = 200
      vi.spyOn(left, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 100, 420, 600))
      vi.spyOn(card, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 750 - left.scrollTop, 420, 144))
      const scrollColumn = vi.spyOn(left, 'scrollIntoView')
      const scrollCard = vi.spyOn(card, 'scrollIntoView')

      fireEvent.click(within(card).getByRole('button', { name: /^一覧の該当行を強調/ }))
      expect(left.scrollTop).toBe(200)
      fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
      expect(card).toHaveFocus()
      expect(left.scrollTop).toBe(642)
      expect(card).toHaveClass('timeline-clue--returned')
      expect(timelineStyles().some((rule) => rule instanceof CSSStyleRule
        && rule.selectorText.includes('.timeline-clue--returned')
        && rule.style.getPropertyValue('outline').includes('--color-accent-text'))).toBe(true)
      await act(async () => vi.advanceTimersByTimeAsync(2500))
      expect(card).not.toHaveClass('timeline-clue--returned')
      expect(scrollColumn).toHaveBeenCalledWith({ block: 'start' })
      expect(scrollCard).not.toHaveBeenCalled()
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('アラームに切り替えて元のカードが消えたら、同じ行を指すアラームのカードと取り違えない', async () => {
    const { clues } = setupAlarmClues()
    const response = populated()
    const firstSignal = {
      ...response.items[0], vcenter_id: ALARM_VCENTER, ref: { entity_moid: ALARM_CLUES.entity_moid, event_type: 'VmPoweredOffEvent' },
    }
    clues.mockImplementation(() => jsonResponse({ ...ALARM_CLUES, first_signal: firstSignal }))
    renderTimeline()
    await answer(0, populated({ items: [firstSignal, ...response.items.slice(1)] }))
    const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
    fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    const alarm = await screen.findByRole('region', { name: 'アラームの手掛かり' })
    expect(within(alarm).getByRole('button', { name: /^一覧の行へ移動/ })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
    expect(screen.getByRole('heading', { name: '自動で見つけた手掛かり' })).toHaveFocus()
  })

  it('アラームの初出イベント種別を強調しても別の vCenter・対象・窓の行は選ばない', async () => {
    setupAlarmClues()
    const original = populated().items[0]
    const alarmEvent = {
      ...original, vcenter_id: ALARM_VCENTER, entity_name: ALARM_CLUES.entity_name,
      ref: { event_type: ALARM_CLUES.new_event_types[0].event_type, entity_moid: ALARM_CLUES.entity_moid },
    }
    renderTimeline()
    await answer(0, populated({
      items: [
        alarmEvent,
        { ...alarmEvent, id: 'event:2', vcenter_id: VC },
        { ...alarmEvent, id: 'event:3', ref: { ...alarmEvent.ref, entity_moid: 'vm-other' } },
        { ...alarmEvent, id: 'event:4', timestamp_utc: ALARM_CLUES.to_utc, end_utc: null },
      ],
    }))
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    openClueComparison()
    const cards = within(screen.getByRole('region', { name: 'アラームの手掛かり' }))
    fireEvent.click(cards.getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    expect(within(screen.getByRole('list', { name: '出来事の一覧' })).queryByRole('button', { name: '手掛かり: 初めて出たイベント種別' }))
      .not.toBeInTheDocument()
  })

  it('行の手掛かりを押すと別のタブを開いてカードに移り、行は開かない', async () => {
    setup()
    renderTimeline()
    const response = populated()
    await answer(0, populated({ highlights: {
      ...response.highlights,
      baseline_status: 'ok',
      unusual_event_types: [{
        vcenter_id: VC, event_type: 'VmPoweredOffEvent', count: 9, band: { low: 2, median: 3, high: 4, weeks: 4 },
      }],
    } }))
    const summary = await rowButton(/VmPoweredOffEvent/)
    const clues = within(summary.closest('li')!).getByRole('group', { name: '関連する手掛かり' })
    expect(clues).toHaveTextContent('手掛かり: 最初の兆候、平常より多いイベント種別')
    expect(within(clues).getAllByRole('button')).toHaveLength(2)
    const goToComparison = within(clues).getByRole('button', { name: '手掛かり: 平常より多いイベント種別' })
    const linkStyle = timelineStyles().find((rule): rule is CSSStyleRule =>
      rule instanceof CSSStyleRule && goToComparison.matches(rule.selectorText)
      && rule.style.getPropertyValue('text-decoration') === 'underline')
    expect(linkStyle?.style.getPropertyValue('min-inline-size')).toBe('var(--spacing-6)')
    expect(linkStyle?.style.getPropertyValue('min-block-size')).toBe('var(--spacing-6)')
    expect(summary).not.toContainElement(goToComparison)
    fireEvent.click(goToComparison)
    const comparison = screen.getByRole('region', { name: '平常より多いイベント種別' })
    expect(within(comparison).getByText('VmPoweredOffEvent', { exact: true }).closest('li')).toHaveFocus()
    expect(summary).toHaveAttribute('aria-expanded', 'false')
  })

  it('同じ行に構成変更が並ぶと種類と時刻を見えるボタン名に添え、それぞれのカードに移る', async () => {
    setup()
    renderTimeline()
    const response = populated()
    const recent = { ...CONFIG_CHANGE, first_utc: '2026-03-22T00:09:00Z', event_ids: [1], user_names: ['operator-c'] }
    const older = { ...CONFIG_CHANGE, event_ids: [1] }
    await answer(0, populated({ highlights: { ...response.highlights, config_changes: [recent, older] } }))
    const row = (await rowButton(/VmPoweredOffEvent/)).closest('li')!
    for (const [time, user] of [['12:09:00', 'operator-c'], ['12:08:00', 'operator-a']]) {
      const button = within(row).getByRole('button', { name: new RegExp(`手掛かり: 構成変更.*VM の構成変更.*${time}`) })
      expect(button).toHaveTextContent(new RegExp(`VM の構成変更.*${time}`))
      expect(button).not.toHaveAttribute('aria-description')
      fireEvent.click(button)
      expect(document.activeElement).toHaveTextContent(user)
    }
  })

  it.each([
    { label: '行の項目が無い応答', withRows: false },
    { label: 'まとまりの行の項目がある応答（Issue #573）', withRows: true },
  ])('障害パターンは検知に使った行だけを強調し、別の操作で同じ対象と時間帯の行を加える（$label）', async ({ withRows }) => {
    setup()
    renderTimeline()
    const response = populated()
    const related = {
      ...response.items[0], id: 'event:22', title: '同じ時間帯に起きた別のイベント',
      ref: { ...response.items[0].ref, event_type: 'OtherEvent' },
    }
    const detection = { ...DETECTED_PATTERN, title: 'PDL', entity_name: 'vm-a', entity_moid: 'vm-10', event_count: 1, event_ids: [1] }
    await answer(0, populated({
      items: [...response.items, related],
      highlights: {
        ...response.highlights,
        detected_patterns: [detection],
        ...(withRows ? { detected_pattern_rows: [{ kind: 'detection', detection }], detected_pattern_rows_total: 1 } : {}),
      },
    }))
    const pattern = within(screen.getByRole('region', { name: '検知した障害パターン' }))
    fireEvent.click(pattern.getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    fireEvent.click(pattern.getByRole('button', { name: /^ほかに同じ対象・同じ時間帯の行が 1 行/ }))
    expect(highlights().map((row) => row.dataset.itemId).sort()).toEqual(['event:1', 'event:22'])
    const relatedRow = (await rowButton(/同じ時間帯に起きた別のイベント/)).closest('li')!
    expect(within(relatedRow).queryByRole('button', { name: '手掛かり: PDL' })).not.toBeInTheDocument()
    expect(within((await rowButton(/VmPoweredOffEvent/)).closest('li')!).getByRole('button', { name: '手掛かり: PDL' })).toBeVisible()
  })

  it.each([
    { kind: 'デバイス', device: 'naa.600A', scope: { kind: 'device', moid: null, name: null, device_id: 'naa.600A' }, relations: {} },
    {
      kind: 'クラスタ', device: 'mpx.vmhba1:C0:T0:L0', scope: { kind: 'cluster', moid: 'domain-c8', name: 'cl01', device_id: null },
      relations: { relations_observed_at: '2026-03-22T00:10:00Z', relations_status: 'ok', candidate_datastores: { total: 5, items: [] } },
    },
  ])('まとまりの行がある応答でも、単独の検知と$kindのまとまりのメンバーのカードを一覧の行と結ぶ（Issue #573）', async ({ device, scope, relations }) => {
    setup()
    renderTimeline()
    const response = populated()
    const single = { ...DETECTED_PATTERN, title: '単独のパターン', entity_name: 'vm-a', entity_moid: 'vm-10', event_count: 1, event_ids: [1] }
    const member = (n: number) => ({
      ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL', level: 'critical' as const, subject: 'device' as const,
      device_id: device, entity_moid: `host-${n}`, entity_name: `esx-${n}`, entity_type: 'HostSystem',
      first_utc: '2026-03-22T00:20:00Z', last_utc: '2026-03-22T00:20:00Z', event_count: 1, event_ids: [20 + n],
    })
    const pdlItem = {
      ...response.items[0], id: 'event:21', title: 'PdlEvent', timestamp_utc: '2026-03-22T00:20:00Z', end_utc: null, count: 1,
      entity_name: 'esx-1', entity_type: 'HostSystem', ref: { event_id: 21, event_type: 'PdlEvent', entity_moid: 'host-1' },
    }
    const members = [member(1), member(2)]
    await answer(0, populated({
      items: [...response.items, pdlItem],
      highlights: {
        ...response.highlights,
        detected_patterns: [...members, single], detected_patterns_total: 3,
        detected_pattern_rows: [
          { kind: 'group', group: {
            group_id: '0123456789abcdef', pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: VC,
            vcenter_name: null, scope, host_count: 2,
            first_utc: '2026-03-22T00:20:00Z', last_utc: '2026-03-22T00:20:00Z', event_count: 2, members, members_total: 2,
            ...relations,
          } },
          { kind: 'detection', detection: single },
        ],
        detected_pattern_rows_total: 2,
      },
    }))
    const patterns = within(screen.getByRole('region', { name: '検知した障害パターン' }))
    // (a) 単独の検知のカード
    const singleCard = patterns.getByText('単独のパターン').closest('li')!
    expect(singleCard).toHaveAttribute('data-clue-key')
    fireEvent.click(within(singleCard).getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    // (b) 上位 20 件に入るまとまりのメンバーのカード
    const details = patterns.getByText('ホストごとの検知（2 件）').closest('details')!
    const memberCard = within(details).getByText('esx-1').closest('li')!
    expect(memberCard).toHaveAttribute('data-clue-key')
    fireEvent.click(patterns.getByText('ホストごとの検知（2 件）'))
    fireEvent.click(within(memberCard).getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:21'])
    // 一覧の行からは、まとまりのカードへ戻る（Issue #573 の PR D）。メンバーの畳んだ中は開かない。
    fireEvent.click(patterns.getByText('ホストごとの検知（2 件）'))
    expect(details).not.toHaveAttribute('open')
    const pdlRow = (await rowButton(/PdlEvent/)).closest('li')!
    expect(within(pdlRow).getAllByRole('button', { name: /^手掛かり: / })).toHaveLength(1)
    fireEvent.click(within(pdlRow).getByRole('button', { name: /^手掛かり: PDL/ }))
    expect(details).not.toHaveAttribute('open')
    expect(details.closest('li')).toHaveFocus()
    fireEvent.click(within((await rowButton(/VmPoweredOffEvent/)).closest('li')!).getByRole('button', { name: /^手掛かり: 単独のパターン/ }))
    expect(singleCard).toHaveFocus()
  })

  it('主の ID がない障害パターンは定義からまとめた行を強調し、種別が違えば従の操作を出す', async () => {
    setup()
    const response = populated()
    const eventType = 'vim.event.HostConnectionLostEvent'
    const loadDefinitions = vi.fn(() => jsonResponse([{
      id: DETECTED_PATTERN.pattern_id, title: DETECTED_PATTERN.title, description: DETECTED_PATTERN.description,
      level: 'error', kind: 'repeat', within_minutes: 60, min_count: 3, steps: [{ event_types: [eventType] }],
    }]))
    harness.extra.set('/api/event-patterns', loadDefinitions)
    const pattern = { ...DETECTED_PATTERN, entity_moid: 'vm-10' }
    const otherEvent = { ...response.items[0], title: '同じ対象の別種別', count: 1 }
    const result = populated({
      items: [otherEvent],
      total_items: 6,
      truncated: true,
      highlights: { ...response.highlights, detected_patterns: [pattern] },
    })
    renderTimeline()
    await answer(0, result)
    const cards = within(screen.getByRole('region', { name: '検知した障害パターン' }))
    expect(loadDefinitions).not.toHaveBeenCalled()
    expect(cards.getByText('該当する行は表示件数の上限により一覧に含まれていません。')).toBeVisible()
    fireEvent.click(cards.getByRole('button', { name: /^同じ対象・同じ時間帯の行（1 行）を強調/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    const merged = { ...otherEvent, id: 'event:2', count: 2, title: eventType, ref: { ...otherEvent.ref, event_type: eventType } }
    await answer(1, { ...result, items: [otherEvent, merged] })
    fireEvent.click(await cards.findByRole('button', { name: /^一覧の行へ移動/ }))
    expect(loadDefinitions).toHaveBeenCalledTimes(1)
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:2'])
    expect(cards.queryByText(/表示件数の上限により一覧/)).not.toBeInTheDocument()
  })

  it('手掛かりから作った強調は調査条件を変えても残し、当たる行が無ければ帯から手掛かりに戻れる', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
    fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights()).toHaveLength(1)
    fireEvent.click(screen.getByLabelText('ログ'))
    loadDraft()
    // 応答を待つ間も、表示中の一覧で強調を続ける。
    expect(highlightNotice()).toHaveTextContent('最初の兆候 の 1 行を強調しています')
    await answer(1)
    expect(harness.calls[1].body.sources).not.toContain('log')
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    expect(screen.getByRole('button', { name: '手掛かりに戻る', exact: true })).toBeVisible()

    // 新しい一覧に当たる行が無いときも消さず、帯で知らせる（押したときと条件が違う）。
    fireEvent.click(screen.getByLabelText('アラート'))
    loadDraft()
    const response = populated()
    await answer(2, { ...response, items: response.items.filter(({ id }) => id !== 'event:1') })
    expect(harness.calls[2].body.sources).not.toContain('alert')
    expect(highlights()).toEqual([])
    const status = screen.getByRole('status', { name: '手掛かりの強調' })
    expect(status).toHaveTextContent(/^条件を変えたため、強調していた行は一覧にありません。$/)
    expect(status.parentElement).toHaveAttribute('data-active', 'true')
    expect(screen.queryByRole('button', { name: '前の行' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
    expect(screen.getByRole('heading', { name: '最初の兆候' }).closest('[data-clue-key]')).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: '強調を解除' }))
    expect(status).toBeEmptyDOMElement()
    expect(status.parentElement).not.toHaveAttribute('data-active')
    expect(screen.getByRole('heading', { name: '出来事の一覧' })).toHaveFocus()
  })

  it('行の移動後に絞り込みで一覧が空になっても、解除時に以前の行へフォーカスを戻さない', async () => {
    setup()
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(await rowButton(/CPU 高負荷: 再発/)).toHaveFocus()

    fireEvent.click(itemFilterButton('構成変更（0）'))
    fireEvent.click(screen.getByRole('button', { name: '絞り込みを解除（すべて）' }))
    expect(itemFilterButton('すべて（5）')).toHaveFocus()
    expect(highlights()).toHaveLength(3)
  })

  it('重要な出来事と構成変更の印は該当行だけに目印を付け、展開せずに現在の並び順の先頭へ移動する', async () => {
    setup()
    renderTimeline()
    await answer(0, markerResponse())
    const marker = overviewMarker(/^アラート 6 件.*この 3 行/)
    expect(marker.getAttribute('aria-label')).toContain(markerRange)
    expect(marker.closest('[role="application"]')).toBeNull()
    const first = await rowButton(/CPU 高負荷: 発火/)
    const middle = await rowButton(/CPU 高負荷: 継続/)
    const last = await rowButton(/CPU 高負荷: 再発/)
    const scrollIntoView = vi.spyOn(pageScrollTarget(first), 'scrollIntoView')
    const sort = screen.getByLabelText('並び順')
    fireEvent.change(sort, { target: { value: 'asc' } })
    fireEvent.click(marker)

    expect(highlights()).toEqual([first.closest('li'), middle.closest('li'), last.closest('li')])
    for (const button of [first, middle, last]) {
      expect(button).toHaveAccessibleName(/選択中/)
      expect(button).toHaveAttribute('aria-expanded', 'false')
    }
    expect(first).toHaveFocus()
    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'start' })
    const markerRegion = screen.getByRole('region', { name: '重要な出来事と構成変更' })
    const previewRows = () => within(markerRegion.querySelector<HTMLElement>('.timeline-item-markers__preview')!)
      .getAllByRole('listitem', { hidden: true })
    expect(previewRows()[0]).toHaveTextContent('CPU 高負荷: 発火')
    const rowTime = within(first).getByText(formatIsoInTimeZone('2026-03-22T00:30:00Z', 'UTC'))
    expect(within(previewRows()[0]).getByText(rowTime.textContent!)).toBeVisible()
    expect(screen.getByRole('status', { name: 'マーカーの強調' }))
      .toHaveTextContent(`アラート・${markerRange} の 3 行を強調しています（出来事 6 件）`)
    expect(within(screen.getByRole('list', { name: '出来事の一覧' })).getAllByText('選択中')).toHaveLength(3)

    fireEvent.change(sort, { target: { value: 'desc' } })
    expect(previewRows()[0]).toHaveTextContent('CPU 高負荷: 再発')
    fireEvent.click(marker)
    expect(last).toHaveFocus()
    expect(last).toHaveAttribute('aria-expanded', 'false')
    expect(harness.calls).toHaveLength(1)
    expect(screen.queryByRole('button', { name: '絞り込み前の期間に戻す' })).not.toBeInTheDocument()
  })

  it('「前の行」「次の行」は強調した行を一覧順に巡って端で折り返し、「強調を解除」で消える', async () => {
    setup()
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    const first = await rowButton(/CPU 高負荷: 発火/)
    const middle = await rowButton(/CPU 高負荷: 継続/)
    const last = await rowButton(/CPU 高負荷: 再発/)
    expect(last).toHaveFocus()
    for (const [action, target] of [
      ['次の行', middle], ['次の行', first], ['次の行', last], ['前の行', first], ['前の行', middle],
    ] as const) {
      const scroll = vi.spyOn(pageScrollTarget(target), 'scrollIntoView')
      fireEvent.click(screen.getByRole('button', { name: action }))
      expect(scroll).toHaveBeenCalledWith({ block: 'start' })
      expect(target).toHaveFocus()
      expect(target).toHaveAttribute('aria-expanded', 'false')
      scroll.mockRestore()
    }
    fireEvent.click(screen.getByRole('button', { name: '強調を解除' }))
    expect(highlightNotice()).toBeNull()
    expect(highlights()).toEqual([])
    expect(within(screen.getByRole('list', { name: '出来事の一覧' })).queryByText('選択中')).toBeNull()
    expect(screen.getByRole('heading', { name: '出来事の一覧' })).toHaveFocus()
  })

  it('並び順を切り替えた後は最後の移動先を、新たに行をフォーカスした場合はその行を起点にする', async () => {
    setup()
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    const oldest = await rowButton(/CPU 高負荷: 発火/)
    const middle = await rowButton(/CPU 高負荷: 継続/)
    const newest = await rowButton(/CPU 高負荷: 再発/)
    const next = screen.getByRole('button', { name: '次の行' })
    fireEvent.click(next)
    expect(middle).toHaveFocus()

    fireEvent.change(screen.getByLabelText('並び順'), { target: { value: 'asc' } })
    act(() => next.focus())
    fireEvent.click(next)
    expect(newest).toHaveFocus()

    act(() => oldest.focus())
    expect(fireEvent.mouseDown(next)).toBe(false)
    fireEvent.click(next)
    expect(middle).toHaveFocus()
  })

  it('強調帯の status を先に用意し、帯の実測と幅変更を行のスクロール余白に反映する', async () => {
    setup()
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly resize: () => void) {}
      observe(element: Element) { observers.set(element, this.resize) }
      disconnect() {}
    })
    renderTimeline()
    const status = screen.getByRole('status', { name: 'マーカーの強調' })
    expect(status).toBeEmptyDOMElement()
    await answer(0, markerResponse())
    const section = screen.getByRole('region', { name: '出来事の一覧' })
    const banner = status.parentElement!
    let height = 80
    Object.defineProperty(banner, 'offsetHeight', { get: () => height })
    const target = await rowButton(/CPU 高負荷: 再発/)
    const scroll = vi.spyOn(pageScrollTarget(target), 'scrollIntoView').mockImplementation(() => {
      expect(section.style.getPropertyValue('--timeline-highlight-height')).toBe('80px')
    })
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(scroll).toHaveBeenCalledWith({ block: 'start' })
    expect(screen.getByRole('status', { name: 'マーカーの強調' })).toBe(status)
    expect(banner).toHaveAttribute('data-active', 'true')
    expect(status).toHaveTextContent('3 行を強調しています')
    height = 126
    act(() => observers.get(banner)!())
    expect(section.style.getPropertyValue('--timeline-highlight-height')).toBe('126px')

    fireEvent.click(screen.getByRole('button', { name: '強調を解除' }))
    expect(screen.getByRole('status', { name: 'マーカーの強調' })).toBe(status)
    expect(status).toBeEmptyDOMElement()
    expect(banner).not.toHaveAttribute('data-active')
    expect(section.style.getPropertyValue('--timeline-highlight-height')).toBe('')
  })

  it('同じ時間帯の別種の印を押すと強調を置き換え、行数と出来事の件数が等しければ件数を省く', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    await answer(0, { ...response, items: response.items.map((item) => ({ ...item, count: 1 })) })
    const eventMarker = overviewMarker(/^イベント 1 件.*この 1 行/)
    const alertMarker = overviewMarker(/^アラート 3 件.*この 3 行/)
    expect(eventMarker.getAttribute('aria-label')).toContain(markerRange)
    expect(alertMarker.getAttribute('aria-label')).toContain(markerRange)
    fireEvent.click(eventMarker)
    const event = await rowButton(/VmPoweredOffEvent/)
    expect(event).toHaveFocus()
    expect(highlights()).toEqual([event.closest('li')])
    expect(screen.queryByRole('button', { name: '前の行' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '次の行' })).not.toBeInTheDocument()
    fireEvent.click(alertMarker)
    expect(highlights()).toHaveLength(3)
    expect(highlights()).not.toContain(event.closest('li'))
    expect(highlightNotice()).toHaveTextContent(/^アラート・.* の 3 行を強調しています$/)
  })

  it('キーボードで強調した行へ移ったあとは、Tab で戻った「次の行」もその行を起点にする', async () => {
    setup()
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    const oldest = await rowButton(/CPU 高負荷: 発火/)
    const newest = await rowButton(/CPU 高負荷: 再発/)
    expect(newest).toHaveFocus()
    const next = screen.getByRole('button', { name: '次の行' })
    // 新しい順の末尾（発火）へキーボードで移り、Tab で帯のボタンへ戻ったつもりでフォーカスだけ移す
    act(() => oldest.focus())
    act(() => next.focus())
    fireEvent.click(next)
    expect(newest).toHaveFocus()
  })

  it('条件を変えた要求が失敗しても強調を保ち、元の条件に戻すと強調が出る', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    const original = window.location.hash
    window.history.replaceState(null, '', original + '&min_score=40')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    // 応答を待つ間も、表示中の一覧で強調を続ける
    expect(highlights()).toHaveLength(3)
    await act(async () => {
      harness.calls[1].resolve(jsonResponse({ detail: '一時的なエラー' }, 500))
    })
    // 応答が無い間は出す行が無いだけで、当たらないとは知らせない
    const status = screen.getByRole('status', { name: 'マーカーの強調' })
    expect(status).toBeEmptyDOMElement()
    expect(status.parentElement).not.toHaveAttribute('data-active')
    window.history.replaceState(null, '', original)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(2, markerResponse())
    expect(harness.calls[2].body.min_score).not.toBe(40)
    // 条件を変えても強調は消していないので、元の条件に戻して強調が出るのは意図した動き
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['alert:4', 'alert:3', 'alert:2'])
    expect(highlightNotice()).toHaveTextContent('3 行を強調しています')
  })

  it('読み込み条件を変えても、新しい応答に当たる行があれば強調を残す', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    const url = new URL(window.location.href)
    window.history.replaceState(null, '', url.hash + '&min_score=40')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(1, markerResponse())
    expect(harness.calls[1].body.min_score).toBe(40)
    expect(highlightNotice()).toHaveTextContent(`アラート・${markerRange} の 3 行を強調しています（出来事 6 件）`)
    expect(highlights()).toHaveLength(3)
  })

  it.each(['スクロール位置', '非強調行のフォーカス'] as const)(
    '直近の期間を読み直すと表示中の一覧に残った行を強調し、移動先が消えたら %s を起点にする',
    async (position) => {
      setup()
      renderTimeline()
      const original = markerResponse()
      const [event, oldest, middleAlert, newest, info] = original.items
      const response = { ...original, items: [
        event, oldest, { ...info, timestamp_utc: '2026-03-22T00:31:00Z' }, middleAlert, newest,
      ] }
      await answer(0, response)
      fireEvent.click(overviewMarker(/^アラート 6 件/))
      expect(highlights()).toHaveLength(3)
      const refresh = () => fireEvent.click(screen.getByRole('button', { name: '更新' }))
      vi.setSystemTime(new Date(Date.now() + 60_000))
      refresh()
      await answer(1, { ...response, items: response.items.filter(({ id }) => id !== 'alert:4') })
      expect(harness.calls[1].body.to).not.toBe(harness.calls[0].body.to)
      const first = await rowButton(/CPU 高負荷: 発火/)
      const middle = await rowButton(/CPU 高負荷: 継続/)
      expect(highlights()).toEqual([middle.closest('li'), first.closest('li')])
      expect(highlightNotice()).toHaveTextContent(/の 2 行を強調しています$/)
      const banner = screen.getByRole('status', { name: 'マーカーの強調' }).parentElement!
      vi.spyOn(banner, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 50, 200, 40))
      const scrolling = position === 'スクロール位置'
      vi.spyOn(middle.closest('li')!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, scrolling ? 30 : 110, 200, 30))
      vi.spyOn(first.closest('li')!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, scrolling ? 110 : 30, 200, 30))
      const next = screen.getByRole('button', { name: '次の行' })
      const origin = scrolling ? next : await rowButton(/UserLoginSessionEvent/)
      act(() => origin.focus())
      fireEvent.click(next)
      expect(first).toHaveFocus()

      // 元の記述は縮めないので、行が戻れば強調も戻る
      refresh()
      await answer(2, response)
      const restored = await rowButton(/CPU 高負荷: 再発/)
      expect(highlights()).toEqual([restored.closest('li'), middle.closest('li'), first.closest('li')])
      expect(restored).toHaveAccessibleName(/選択中/)
    },
  )

  it('一時的な読み込み失敗では強調を保ち、次に成功した応答と照らし合わせる', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    await answer(0, response)
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    const status = screen.getByRole('status', { name: 'マーカーの強調' })
    expect(highlights()).toHaveLength(3)

    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    await act(async () => {
      harness.calls[1].resolve(jsonResponse({ detail: '一時的なエラー' }, 500))
    })
    expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('リクエストに失敗しました。時間をおいて再度お試しください。')
    expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveFocus()
    expect(screen.getByRole('status', { name: 'マーカーの強調' })).toBe(status)
    expect(status).toBeEmptyDOMElement()
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    await answer(2, { ...response, items: response.items.filter(({ id }) => id !== 'alert:4') })
    expect(highlights().map((row) => row.getAttribute('data-item-id'))).toEqual(['alert:3', 'alert:2'])
    expect(status).toHaveTextContent('2 行を強調しています')

    // 元の記述は縮めないので、次の応答で行が戻れば強調も戻る
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(3, response)
    expect(highlights().map((row) => row.getAttribute('data-item-id'))).toEqual(['alert:4', 'alert:3', 'alert:2'])
  })

  it('新しい応答に当たる行が一つもなければ帯で知らせ、次の応答で行が戻れば強調を戻す。解除したら戻さない', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    const withoutAlerts = { ...response, items: response.items.filter(({ kind }) => kind !== 'alert') }
    await answer(0, response)
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    const status = screen.getByRole('status', { name: 'マーカーの強調' })
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, withoutAlerts)
    expect(highlightNotice()).toBeNull()
    // 押したときと同じ条件で読み直して行が消えたときは、条件を変えたとは書かない
    expect(status).toHaveTextContent(/^読み直した一覧に、強調していた行はありません。$/)
    expect(status.parentElement).toHaveAttribute('data-active', 'true')
    expect(screen.getByRole('button', { name: '強調を解除' })).toBeVisible()
    // マーカーからの強調には戻る手掛かりが無い
    expect(screen.queryByRole('button', { name: '手掛かりに戻る', exact: true })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'すべてに戻す' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(2, response)
    expect(highlights()).toHaveLength(3)
    expect(highlightNotice()).toHaveTextContent('3 行を強調しています')

    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(3, withoutAlerts)
    fireEvent.click(screen.getByRole('button', { name: '強調を解除' }))
    expect(status).toBeEmptyDOMElement()
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(4, response)
    expect(highlights()).toEqual([])
    expect(status).toBeEmptyDOMElement()
  })

  it('拡大して「絞り込み前の期間に戻す」を押すと、まとめた行の ID が変わってもマーカーの強調が戻る', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    await answer(0, response)
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
    chart.focus()
    fireEvent.keyDown(chart, { key: 'ArrowRight' })
    fireEvent.keyDown(chart, { key: 'ArrowRight' }) // 2 本目: 00:20〜00:40
    fireEvent.keyDown(chart, { key: 'Enter' })
    // 拡大した期間ではまとめる間隔が短くなり、行が分かれて別の ID の行が増える。
    const [event, first, middle, last, info] = response.items
    const split = { ...last, id: 'alert:5', timestamp_utc: '2026-03-22T00:33:00Z', title: 'CPU 高負荷: 分割', count: 2 }
    await answer(1, {
      ...response, from_utc: '2026-03-22T00:20:00Z', to_utc: '2026-03-22T00:40:00Z', bucket_seconds: 300,
      overview: ['00:20', '00:25', '00:30', '00:35'].map((time) => bucket(`2026-03-22T${time}:00Z`, 1, 1, 1)),
      items: [event, first, middle, split, { ...last, count: 2 }],
    })
    expect(harness.calls[1].body).toMatchObject({ from: '2026-03-22T00:20:00.000Z', to: '2026-03-22T00:40:00.000Z' })
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['alert:4', 'alert:5', 'alert:3', 'alert:2'])
    // 拡大で強調を移したり開いたりはしない
    expect(screen.getByRole('application', { name: /件数の推移グラフ/ })).toHaveFocus()

    fireEvent.click(screen.getByRole('button', { name: '絞り込み前の期間に戻す' }))
    // 戻した期間では、アラートが 1 行にまとまり、先頭の ID が押したときと違う。
    const merged = { ...first, id: 'alert:9', title: 'CPU 高負荷: まとめ', end_utc: '2026-03-22T00:34:00Z', count: 7 }
    await answer(2, { ...response, items: [event, merged, info] })
    expect(harness.calls[2].body.from).not.toBe('2026-03-22T00:20:00.000Z')
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['alert:9'])
    expect(highlightNotice()).toHaveTextContent(`アラート・${markerRange} の 1 行を強調しています（出来事 7 件）`)
  })

  it('アプリのタブを切り替えて戻っても、強調を保ち読み直した一覧と照らし合わせる', async () => {
    setup()
    const { rerender } = renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    const showTab = (active: boolean) => rerender(
      <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} active={active} /></TimeZoneProvider></ThemeProvider>,
    )
    window.history.replaceState(null, '', '/#/settings/vcenters')
    showTab(false)
    expect(highlights()).toHaveLength(3)
    window.history.replaceState(null, '', '/#/timeline')
    showTab(true)
    expect(highlights()).toHaveLength(3)
    // 戻ったときの読み直しで、まとめ方が変わって ID が替わっても、当て方で強調を続ける。
    const response = markerResponse()
    const [event, first, , , info] = response.items
    await answer(1, { ...response, items: [event, { ...first, id: 'alert:9', end_utc: '2026-03-22T00:34:00Z', count: 6 }, info] })
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['alert:9'])
    expect(highlightNotice()).toHaveTextContent('1 行を強調しています')
  })

  it('拡大してから印を押し、「絞り込み前の期間に戻す」で戻すと、範囲の前から始まり押した行を含むまとめた行に当たる', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    await answer(0, response)
    const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
    chart.focus()
    fireEvent.keyDown(chart, { key: 'ArrowRight' })
    fireEvent.keyDown(chart, { key: 'ArrowRight' }) // 2 本目: 00:20〜00:40
    fireEvent.keyDown(chart, { key: 'Enter' })
    // 拡大した期間では、00:31 の電源オフのイベントが単独の行になっている。
    const [event, first, middle, last, info] = response.items
    const zoomed = { ...event, id: 'event:31', timestamp_utc: '2026-03-22T00:31:00Z', end_utc: null, count: 1, ref: { ...event.ref, event_id: 31 } }
    await answer(1, {
      ...response, from_utc: '2026-03-22T00:20:00Z', to_utc: '2026-03-22T00:40:00Z', bucket_seconds: 300,
      overview: ['00:20', '00:25', '00:30', '00:35'].map((time) => bucket(`2026-03-22T${time}:00Z`, 1, 1, 1)),
      items: [first, zoomed, middle, last],
    })
    // 拡大した期間で 00:30〜00:35 のイベントの印を押す。
    fireEvent.click(overviewMarker(/^イベント 1 件/))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:31'])

    fireEvent.click(screen.getByRole('button', { name: '絞り込み前の期間に戻す' }))
    // 戻した期間では、00:28 から 00:33 までの同じイベントが 1 行にまとまる（始まりは押した印の範囲の前、先頭の ID も違う）。
    const merged = { ...event, id: 'event:28', timestamp_utc: '2026-03-22T00:28:00Z', end_utc: '2026-03-22T00:33:00Z', count: 2, ref: { ...event.ref, event_id: 28 } }
    await answer(2, { ...response, items: [merged, first, middle, last, info] })
    expect(harness.calls[2].body.from).not.toBe('2026-03-22T00:20:00.000Z')
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:28'])
    expect(highlightNotice()).toHaveTextContent('の 1 行を強調しています（出来事 2 件）')
  })

  it('マーカーの強調は押したときの vCenter・対象に限り、対象を外したり別の対象の入口へ移ったりしても別の対象の行を強調しない', async () => {
    setup()
    const fixed = 'from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z'
    window.history.replaceState(null, '', `/#/timeline?vcenter_id=${VC}&entity_moid=vm-10&entity=vm-a&${fixed}`)
    renderTimeline()
    const response = populated()
    await answer(0, response)
    expect(harness.calls[0].body).toMatchObject({ vcenter_id: VC, entity_moid: 'vm-10', entity: 'vm-a' })
    fireEvent.click(overviewMarker(/^イベント 3 件/))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])

    // 対象を外して読み直すと、同じ時間帯に別の対象（vm-20）のイベントが並ぶ。
    const otherTarget = {
      ...response.items[0], id: 'event:20', timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, title: 'VmReconfiguredEvent',
      entity_name: 'vm-b', count: 1, ref: { event_id: 20, event_type: 'VmReconfiguredEvent', entity_moid: 'vm-20' },
    }
    window.history.replaceState(null, '', `/#/timeline?${fixed}`)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(1, { ...response, items: [...response.items, otherTarget] })
    expect(harness.calls[1].body.entity_moid).toBeUndefined()
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])

    // アプリ内の入口から別の対象へ移っても（入口を決め直しても強調は消さない）、別の対象の行には当てない。
    window.history.replaceState(null, '', timelineEntryHash({ at: '2026-03-22T00:12:00Z', vcenterId: VC, entityMoid: 'vm-20', entity: 'vm-b' }))
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(2, { ...response, items: [otherTarget] })
    expect(harness.calls[2].body).toMatchObject({ entity_moid: 'vm-20' })
    expect(highlights()).toEqual([])
    expect(screen.getByRole('status', { name: 'マーカーの強調' })).toHaveTextContent(/条件を変えたため、強調していた行は一覧にありません。$/)
  })

  it('手掛かりの強調は、期間を広げても押したときの期間の外の行には当てない', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    const response = populated()
    await answer(0, response)
    const card = screen.getByRole('heading', { name: '影響の大きい対象' }).parentElement!
    fireEvent.click(within(card).getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])

    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T02:00:00Z')
    fireEvent(window, new HashChangeEvent('hashchange'))
    const later = { ...response.items[0], id: 'event:5', timestamp_utc: '2026-03-22T01:30:00Z', end_utc: null, count: 1, ref: { ...response.items[0].ref, event_id: 5 } }
    await answer(1, { ...response, to_utc: '2026-03-22T02:00:00Z', items: [...response.items, later] })
    expect(harness.calls[1].body.to).toBe('2026-03-22T02:00:00.000Z')
    expect(within(screen.getByRole('list', { name: '出来事の一覧' })).getAllByRole('listitem')).toHaveLength(4)
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
  })

  it('手掛かりからの強調は、読み直しで行の ID が替わっても手掛かりの当て方で当たり直す', async () => {
    setup()
    renderTimeline()
    const response = populated()
    await answer(0, response)
    const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
    fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    // 読み直すと、同じ出来事が別の先頭 ID のまとめた行になる（種類・対象が同じで、兆候の時刻を含む）。
    const [first, ...rest] = response.items
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, { ...response, items: [{ ...first, id: 'event:7', timestamp_utc: '2026-03-22T00:08:00Z' }, ...rest] })
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:7'])
    expect(screen.getByRole('status', { name: '手掛かりの強調' })).toHaveTextContent('最初の兆候 の 1 行を強調しています')
  })

  it('起点を付けて読み直しても、強調を保つ', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    await answer(0, markerResponse())
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    window.history.replaceState(null, '', window.location.hash + '&anchor=2026-03-22T00:30:00Z')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await answer(1, { ...markerResponse(), anchor_utc: '2026-03-22T00:30:00Z' })
    expect(harness.calls[1].body.anchor).toBe('2026-03-22T00:30:00.000Z')
    expect(highlights()).toHaveLength(3)
  })

  it('再集計中に前の結果の上で押した強調は、新しい条件の一覧に当たらなければ「条件を変えたため」と知らせる', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    const response = markerResponse()
    await answer(0, response)
    window.history.replaceState(null, '', window.location.hash + '&min_score=40')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    // 読み直しの間は前の結果が残る。その上で印を押す。
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    expect(highlights()).toHaveLength(3)
    await answer(1, { ...response, items: response.items.filter(({ kind }) => kind !== 'alert') })
    expect(harness.calls[1].body.min_score).toBe(40)
    expect(screen.getByRole('status', { name: 'マーカーの強調' }))
      .toHaveTextContent(/^条件を変えたため、強調していた行は一覧にありません。$/)
  })

  it('種別を外して読み直し、押した行が前の行とまとまっても（期間の長さは同じ）、まとめた行を強調する', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    const response = populated()
    const [event, alert] = response.items
    // 同じ種別・対象・レベルの 2 つのイベントの間にログの行があり、別の行になっている。
    const before = { ...event, timestamp_utc: '2026-03-22T00:15:00Z', end_utc: null, count: 1 }
    const log = { ...LOG_ITEM_EXAMPLE, timestamp_utc: '2026-03-22T00:18:00Z', end_utc: null, level: 'error', count: 1 }
    const after = { ...event, id: 'event:5', timestamp_utc: '2026-03-22T00:25:00Z', end_utc: null, count: 1, ref: { ...event.ref, event_id: 5 } }
    await answer(0, { ...response, items: [before, log, after, alert] })
    const range = ['2026-03-22T00:20:00Z', '2026-03-22T00:40:00Z'].map((time) => formatIsoInTimeZone(time, 'UTC')).join(' ～ ')
    const eventMarker = within(screen.getByRole('region', { name: '重要な出来事と構成変更' }))
      .getAllByRole('button', { name: /^イベント 1 件/ }).find((button) => button.getAttribute('aria-label')!.includes(range))!
    fireEvent.click(eventMarker)
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:5'])

    // ログを外すと、2 つのイベントは前のイベントの ID の 1 行にまとまる（始まりは押した印の範囲の前）。
    fireEvent.click(screen.getByLabelText('ログ'))
    loadDraft()
    await answer(1, { ...response, items: [{ ...before, end_utc: '2026-03-22T00:25:00Z', count: 2 }, alert] })
    expect(harness.calls[1].body.sources).not.toContain('log')
    expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
    expect(highlightNotice()).toHaveTextContent('の 1 行を強調しています（出来事 2 件）')
  })

  it('当たる行が無いときの「手掛かりに戻る」は、元のカードが今の結果に無ければ手掛かりの見出しへ移る', async () => {
    setup()
    renderTimeline()
    const response = populated()
    await answer(0, response)
    const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
    fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
    fireEvent.click(screen.getByLabelText('ログ'))
    loadDraft()
    await answer(1, {
      ...response,
      items: response.items.filter(({ id }) => id !== 'event:1'),
      highlights: { ...response.highlights, first_signal: null },
    })
    expect(screen.queryByRole('heading', { name: '最初の兆候' })).not.toBeInTheDocument()
    expect(screen.getByRole('status', { name: '手掛かりの強調' })).toHaveTextContent('条件を変えたため、強調していた行は一覧にありません。')
    fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
    expect(screen.getByRole('heading', { name: '自動で見つけた手掛かり' })).toHaveFocus()
  })

  it('「出来事のマーカー」を省いても、マーカーで付けた強調の出どころを帯に書く', async () => {
    setup()
    renderTimeline()
    const response = markerResponse()
    await answer(0, response)
    fireEvent.click(overviewMarker(/^アラート 6 件/))
    const toggle = screen.getByRole('button', { name: '出来事のマーカー' })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByRole('region', { name: '重要な出来事と構成変更' })).not.toBeInTheDocument()
    const status = screen.getByRole('status', { name: 'マーカーの強調' })
    expect(status).toHaveTextContent(`件数の推移のマーカー（アラート・${markerRange}）の 3 行を強調しています（出来事 6 件）`)
    expect(highlights()).toHaveLength(3)

    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, { ...response, items: response.items.filter(({ kind }) => kind !== 'alert') })
    expect(status).toHaveTextContent(
      `件数の推移のマーカー（アラート・${markerRange}）: 読み直した一覧に、強調していた行はありません。`,
    )

    fireEvent.click(toggle)
    expect(status).toHaveTextContent(/^読み直した一覧に、強調していた行はありません。$/)
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(2, response)
    expect(status).toHaveTextContent(`アラート・${markerRange} の 3 行を強調しています（出来事 6 件）`)
  })

  it('対象名だけで絞ったときは影響範囲の欄も要求も出さない', async () => {
    setup()
    const impact = vi.fn(() => jsonResponse({}))
    harness.extra.set('/api/inventory/impact?', impact)
    window.history.replaceState(null, '', timelineEntryHash({ at: '2026-03-22T00:30:00Z', vcenterId: VC, entity: 'vm-a' }))
    renderTimeline()
    await answer(0)
    expect(harness.calls[0].body.entity).toBe('vm-a')
    expect(impact).not.toHaveBeenCalled()
    expect(screen.queryByRole('heading', { name: '影響範囲' })).not.toBeInTheDocument()
  })

  const configDiffResponse = (overrides: Record<string, unknown> = {}) => ({
    target: { moid: 'vm-10', entity_type: 'VirtualMachine', name: 'vm-a' },
    status: 'ok', recorded_since: '2026-03-21T00:00:00Z', first_success_at: '2026-03-21T00:00:00Z', last_success_at: CONFIG_DIFF.observed_at,
    items: [CONFIG_DIFF], total: 1, ...overrides,
  })
  const configSection = () => within(screen.getByRole('region', { name: '構成の差分' }))

  it('対象名だけの絞り込みでは、構成の差分の欄も要求も出さない', async () => {
    setup()
    const diffs = vi.fn(() => jsonResponse(configDiffResponse()))
    harness.extra.set('/api/inventory/config-diffs?', diffs)
    window.history.replaceState(null, '', timelineEntryHash({ at: '2026-03-22T00:30:00Z', vcenterId: VC, entity: 'vm-a' }))
    renderTimeline()
    await answer(0)
    expect(screen.queryByRole('region', { name: '構成の差分' })).not.toBeInTheDocument()
    expect(diffs).not.toHaveBeenCalled()
  })

  it('期間・対象が同じなら再集計やタブ移動で要求し直さず、期間または対象が変われば読み直す', async () => {
    setup()
    const diffs = vi.fn<(url: string) => Response>(() => jsonResponse(configDiffResponse()))
    harness.extra.set('/api/inventory/config-diffs?', diffs)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    const { rerender } = renderTimeline()
    const item = await configSection().findByText('VM の構成・CPU の数: 2 → 4')
    const query = (index: number) => Object.fromEntries(new URL(diffs.mock.calls[index][0], location.origin).searchParams)
    expect(query(0)).toEqual({
      vcenter_id: VC, entity_moid: 'vm-10', from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z',
    })
    await answer(0)
    fireEvent.click(screen.getByLabelText('イベント'))
    loadDraft()
    await answer(1)
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(2)
    const showTab = (active: boolean) => rerender(
      <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} active={active} /></TimeZoneProvider></ThemeProvider>,
    )
    window.history.replaceState(null, '', '/#/settings/vcenters')
    showTab(false)
    window.history.replaceState(null, '', '/#/timeline')
    showTab(true)
    expect(configSection().getByText('VM の構成・CPU の数: 2 → 4')).toBe(item)
    expect(diffs).toHaveBeenCalledTimes(1)
    const navigate = (hash: string) => {
      window.history.replaceState(null, '', hash)
      fireEvent(window, new HashChangeEvent('hashchange'))
    }
    const changedPeriod = FIXED_IMPACT_HASH.replace('T01:00:00Z', 'T02:00:00Z')
    navigate(changedPeriod)
    await waitFor(() => expect(diffs).toHaveBeenCalledTimes(2))
    expect(query(1).to).toBe('2026-03-22T02:00:00.000Z')
    navigate(changedPeriod.replace('vm-10', 'vm-20'))
    await waitFor(() => expect(diffs).toHaveBeenCalledTimes(3))
    expect(query(2).entity_moid).toBe('vm-20')
  })

  it('対象を切り替えた後に古い差分が届いても、新しい対象の欄を上書きしない', async () => {
    setup()
    let finish!: (response: Response) => void
    const oldResponse = new Promise<Response>((resolve) => { finish = resolve })
    const originalFetch = globalThis.fetch
    const oldDiff = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(() => oldResponse)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('/api/inventory/config-diffs?') && String(input).includes('entity_moid=vm-10')
        ? oldDiff(input, init) : originalFetch(input, init),
    ))
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({
      target: { moid: 'vm-20', entity_type: 'VirtualMachine', name: 'vm-b' },
      items: [], total: 0,
    })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await waitFor(() => expect(oldDiff).toHaveBeenCalledTimes(1))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH.replace('vm-10', 'vm-20'))
    fireEvent(window, new HashChangeEvent('hashchange'))
    await configSection().findByText('vm-b')
    expect(oldDiff.mock.calls[0][1]?.signal?.aborted).toBe(true)
    await act(async () => { finish(jsonResponse(configDiffResponse())) })
    expect(configSection().getByText('vm-b')).toBeInTheDocument()
    expect(configSection().queryByText(/CPU の数/)).not.toBeInTheDocument()
  })

  it('新しい順に出し、観測の幅・200 件の上限・記録をやり直す前の値を添える', async () => {
    setup()
    const newer = { ...CONFIG_DIFF, id: 300, attribute_label: 'メモリ', observed_at: '2026-03-22T00:20:00Z' }
    const filler = Array.from({ length: 198 }, (_, index) => ({ ...CONFIG_DIFF, id: index + 10, attribute_label: '補足項目' }))
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({
      items: [CONFIG_DIFF, ...filler, newer], total: 201, recorded_since: '2026-03-22T00:30:00Z', first_success_at: '2026-03-22T00:15:00Z',
    })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await configSection().findByText('201 件のうち新しい 200 件を出しています')
    const rows = configSection().getAllByRole('listitem')
    expect(rows[0]).toHaveTextContent('メモリ')
    const cpu = rows.at(-1)
    expect(cpu).toHaveTextContent('CPU の数')
    expect(cpu).toHaveTextContent(`${formatIsoInTimeZone(CONFIG_DIFF.changed_after, 'UTC')} から ${formatIsoInTimeZone(CONFIG_DIFF.observed_at, 'UTC')} の間`)
    expect(cpu).toHaveTextContent('記録をやり直す前の値')
    expect(rows[0]).not.toHaveTextContent('記録をやり直す前の値')
    expect(configSection().getByText(/観測の時刻/)).toBeInTheDocument()
  })

  // 分散スイッチは別に記録する（Issue #567）。構成の全体の話に読めない文にする。
  const DVS_AT = '2026-03-22T00:20:00Z'
  it.each<[string, Record<string, unknown>, string]>([
    ['分散スイッチの設定が無効', { status: 'disabled', disabled_by: 'INVENTORY_CONFIG_DVS_ENABLED' }, '分散スイッチの構成の記録は無効です（INVENTORY_CONFIG_DVS_ENABLED）。'],
    ['親の設定が無効', { status: 'disabled', disabled_by: 'SCHEDULER_ENABLED' }, '分散スイッチの構成の記録は無効です（SCHEDULER_ENABLED）。'],
    ['接続が無効', { status: 'disabled', disabled_by: 'vcenter' }, 'vCenter の接続が無効のため、分散スイッチの構成を記録していません。'],
    ['一度も読めていない', { status: 'not_recorded', last_success_at: null, last_failure_at: DVS_AT }, 'まだ分散スイッチの構成を読み取っていません。'],
    ['失敗中', { last_success_at: CONFIG_DIFF.observed_at, last_failure_at: DVS_AT },
      `分散スイッチの構成を読めていません。最後に読めたのは ${formatIsoInTimeZone(CONFIG_DIFF.observed_at, 'UTC')} です。`],
    ['失敗の後に読めた', { last_success_at: DVS_AT, last_failure_at: CONFIG_DIFF.observed_at }, 'この期間に観測した構成の差分はありません'],
  ])('分散スイッチの記録の状態を示す（%s）', async (_name, overrides, message) => {
    setup()
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({
      source: 'dvs', disabled_by: null, last_failure_at: null, items: [], total: 0, ...overrides,
    })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await configSection().findByText(message)
    expect(configSection().getByRole('status').textContent).toBe(message)
  })

  it('構成の記録では、無効にしている設定や最後の失敗によらず、今までの文を出す', async () => {
    setup()
    const responses = [
      { status: 'disabled', disabled_by: 'INVENTORY_CONFIG_ENABLED' }, { last_failure_at: '2026-03-23T00:00:00Z' },
    ]
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({
      source: 'config', items: [], total: 0, ...responses.shift(),
    })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    const first = renderTimeline()
    await configSection().findByText('構成の差分の記録は無効です')
    first.unmount()
    renderTimeline()
    await configSection().findByText('この期間に観測した構成の差分はありません')
  })

  it.each([
    ['disabled', '構成の差分の記録は無効です'],
    ['not_recorded', 'まだ構成を読み取っていません'],
    ['ok', 'この期間に観測した構成の差分はありません'],
  ])('構成の差分が %s のときに状態を示す', async (status, message) => {
    setup()
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({
      status, recorded_since: status === 'ok' ? '2026-03-22T00:05:00Z' : null,
      items: status === 'disabled' ? [CONFIG_DIFF] : [], total: status === 'disabled' ? 1 : 0,
    })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await configSection().findByText(message)
    expect(configSection().getByRole('status')).toHaveTextContent(message)
    if (status === 'disabled') {
      const list = configSection().getByRole('list', { name: '観測した構成の差分' })
      expect(within(list).getByText(/CPU の数/)).toBeInTheDocument()
      expect(list.closest('[aria-live], [role="status"]')).toBeNull()
      expect(configSection().getByText(/観測の時刻/)).toBeInTheDocument()
    } else {
      expect(configSection().queryByText(/観測の時刻/)).not.toBeInTheDocument()
    }
    if (status === 'not_recorded') {
      expect(configSection().getByRole('link', { name: '設定の vCenter 一覧' })).toHaveAttribute('href', '#/settings/vcenters')
    }
    if (status === 'ok') expect(configSection().getByText(/記録は/)).toHaveTextContent(`記録は ${formatIsoInTimeZone('2026-03-22T00:05:00Z', 'UTC')} から`)
  })

  it('記録の開始以降の期間では、0 件の表示に記録開始の注記を重ねない', async () => {
    setup()
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({ items: [], total: 0 })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await configSection().findByText('この期間に観測した構成の差分はありません')
    expect(configSection().queryByText(/記録は .*から/)).not.toBeInTheDocument()
  })

  it.each([{ diffs: null }, { diffs: [] }])('差分が $diffs の構成変更には差分の表示を足さない', async ({ diffs }) => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: { config_changes: [{ ...CONFIG_CHANGE, diffs, diffs_total: 4 }] } }))
    const card = within(await screen.findByRole('region', { name: '構成変更' }))
    expect(card.getByText('VM の構成変更')).toBeInTheDocument()
    expect(card.queryByRole('list', { name: '観測した構成の差分' })).not.toBeInTheDocument()
    expect(card.queryByText(/ほか .*件/)).not.toBeInTheDocument()
  })

  it('カードと欄で追加・削除・入れ替わりを同じように折りたたみ、カードに残り件数を出す', async () => {
    setup()
    const unmatched = [
      { ...DISK_ADDED, id: 4, entity_moid: 'vm-other' },
      { ...DISK_REMOVED, id: 5, observed_at: '2026-03-22T00:15:00Z' },
      { ...DISK_ADDED, id: 6, category: 'host_vswitch' },
      { ...DISK_REMOVED, id: 7, element: 'disk:2001' },
      { ...DISK_ADDED, id: 8, vcenter_id: '22222222-2222-4222-8222-222222222222' },
    ]
    const diffs = [DISK_ADDED, ...unmatched, DISK_REMOVED]
    // 欄は API の対象が一つなので、対象違いの行はカードだけに入れる。
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({
      items: [DISK_ADDED, unmatched[1], unmatched[2], unmatched[3], DISK_REMOVED], total: 5,
    })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await answer(0, emptyViewResponse({
      highlights: { config_changes: [{ ...CONFIG_CHANGE, diffs, diffs_total: 9 }] },
    }))
    const card = within(await screen.findByRole('region', { name: '構成変更' }))
    for (const [area, additions] of [[card, 3], [configSection(), 1]] as const) {
      const exchange = (await area.findByText(/Hard disk 1・入れ替わり/)).closest('details')!
      expect(exchange).not.toHaveAttribute('open')
      expect(within(exchange).getByText('uuid: old-uuid')).toBeInTheDocument()
      expect(within(exchange).getByText('uuid: new-uuid')).toBeInTheDocument()
      fireEvent.click(within(exchange).getByText(/Hard disk 1・入れ替わり/))
      expect(exchange).toHaveAttribute('open')
      const added = area.getAllByText(/Hard disk 1・追加/)
      const removed = area.getAllByText(/Hard disk 1・削除/)
      expect(added).toHaveLength(additions)
      expect(removed).toHaveLength(2)
      for (const [summary, value] of [[added[0], 'new-uuid'], [removed[0], 'old-uuid']] as const) {
        const details = summary.closest('details')!
        expect(details).not.toHaveAttribute('open')
        expect(within(details).getByText('uuid: ' + value)).toBeInTheDocument()
      }
    }
    expect(card.getByText('ほか 2 件')).toBeInTheDocument()
    expect(card.getByText(/対象で絞ると.*全件/)).toBeInTheDocument()
  })

  it.each([
    { entity_moid: 'vm-other' },
    { vcenter_id: '22222222-2222-4222-8222-222222222222' },
    { observed_at: '2026-03-22T00:15:00Z' },
    { category: 'host_vswitch' },
    { element: 'disk:2001' },
    { vcenter_id: null, entity_moid: null },
  ])('異なる対象・観測・種類・要素の差分を入れ替わりにまとめない（%j）', async (different) => {
    setup()
    renderTimeline()
    const removed = different.entity_moid === null
      ? { ...DISK_REMOVED, vcenter_id: null, entity_moid: null }
      : DISK_REMOVED
    await answer(0, emptyViewResponse({
      highlights: { config_changes: [{ ...CONFIG_CHANGE, diffs: [removed, { ...DISK_ADDED, ...different }] }] },
    }))
    const card = within(await screen.findByRole('region', { name: '構成変更' }))
    expect(card.getByText(/Hard disk 1・追加/)).toBeInTheDocument()
    expect(card.getByText(/Hard disk 1・削除/)).toBeInTheDocument()
    expect(card.queryByText(/入れ替わり/)).not.toBeInTheDocument()
  })

  it.each([201, 202])('入れ替わりの片方が 201 行目のときは実際の表示件数を使う（全 %s 件）', async (total) => {
    setup()
    const items = [
      ...Array.from({ length: 199 }, (_, index) => ({ ...CONFIG_DIFF, id: index + 10 })),
      DISK_ADDED, DISK_REMOVED,
    ]
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse(configDiffResponse({ items, total })))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await configSection().findByText(/Hard disk 1・入れ替わり/)
    if (total === 201) expect(configSection().queryByText(/件のうち新しい/)).not.toBeInTheDocument()
    else expect(configSection().getByText('202 件のうち新しい 201 件を出しています')).toBeInTheDocument()
  })

  it.each([404, 500])('構成の差分を取得できない場合の状態を知らせる（%s）', async (code) => {
    setup()
    harness.extra.set('/api/inventory/config-diffs?', () => jsonResponse({}, code))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    expect(configSection().getByRole('status')).toHaveTextContent('構成の差分を読み込み中…')
    const expected = code === 404 ? 'この vCenter は登録されていません。' : '構成の差分を読み込めませんでした。'
    await waitFor(() => expect(configSection().getByRole('status')).toHaveTextContent(expected))
  })

  it.each([
    { action: '更新', empty: false },
    { action: 'タブ復帰', empty: false },
    { action: '更新', empty: true },
  ])('直近の期間で $action したとき、新しい応答まで直前の差分を保つ（0 件: $empty）', async ({ action, empty }) => {
    setup()
    const rollingHash = `/#/timeline?vcenter_id=${VC}&entity_moid=vm-10`
    window.history.replaceState(null, '', rollingHash)
    vi.setSystemTime(new Date('2026-03-22T01:00:00Z'))
    const originalFetch = globalThis.fetch
    let finish!: (response: Response) => void
    const nextResponse = new Promise<Response>((resolve) => { finish = resolve })
    const initial = empty ? { items: [], total: 0, recorded_since: '2026-03-22T00:01:00Z' } : {}
    const diffs = vi.fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(jsonResponse(configDiffResponse(initial)))
      .mockReturnValueOnce(nextResponse)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('/api/inventory/config-diffs?') ? diffs(String(input)) : originalFetch(input, init),
    ))
    const { rerender } = renderTimeline()
    const old = await configSection().findByText(empty ? /記録は/ : 'VM の構成・CPU の数: 2 → 4')
    await answer(0)
    vi.setSystemTime(new Date('2026-03-22T01:03:00Z'))
    if (action === '更新') {
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
    } else {
      const showTab = (active: boolean) => rerender(
        <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} active={active} /></TimeZoneProvider></ThemeProvider>,
      )
      window.history.replaceState(null, '', '/#/settings/vcenters')
      showTab(false)
      window.history.replaceState(null, '', '/#/timeline')
      showTab(true)
    }
    await waitFor(() => expect(diffs).toHaveBeenCalledTimes(2))
    expect(new URL(diffs.mock.calls[1][0], location.origin).searchParams.get('to')).toBe('2026-03-22T01:03:00.000Z')
    expect(old).toBeInTheDocument()
    expect(configSection().getByRole('status')).toHaveTextContent('構成の差分を更新中…')
    await act(async () => { finish(jsonResponse(configDiffResponse({ items: [{ ...CONFIG_DIFF, new_value: 6 }] }))) })
    expect(configSection().getByText('VM の構成・CPU の数: 2 → 6')).toBeInTheDocument()
  })

  it.each([
    { previous: '一覧', changed: 'from', status: 200 },
    { previous: '0 件', changed: 'to', status: 200 },
    { previous: 'エラー', changed: 'to', status: 500 },
  ])('固定期間の $changed だけを変えると、$previous の結果に代わって更新状態を知らせる', async ({ previous, changed, status }) => {
    setup()
    const originalFetch = globalThis.fetch
    let finish!: (response: Response) => void
    const nextResponse = new Promise<Response>((resolve) => { finish = resolve })
    const initial = previous === '0 件' ? { items: [], total: 0, recorded_since: '2026-03-22T00:05:00Z' } : {}
    const diffs = vi.fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(jsonResponse(configDiffResponse(initial), status))
      .mockReturnValueOnce(nextResponse)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('/api/inventory/config-diffs?') ? diffs(String(input)) : originalFetch(input, init),
    ))
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    const old = previous === '一覧'
      ? await configSection().findByText('VM の構成・CPU の数: 2 → 4')
      : previous === '0 件' ? await configSection().findByText(/記録は/) : null
    if (previous === 'エラー') await configSection().findByText('構成の差分を読み込めませんでした。')
    await answer(0)

    const hash = changed === 'from'
      ? FIXED_IMPACT_HASH.replace('T00:00:00Z', 'T00:15:00Z')
      : FIXED_IMPACT_HASH.replace('T01:00:00Z', 'T02:00:00Z')
    window.history.replaceState(null, '', hash)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(diffs).toHaveBeenCalledTimes(2))
    const region = configSection()
    expect(region.getByRole('status')).toHaveTextContent('構成の差分を更新中…')
    expect(region.queryByText('この期間に観測した構成の差分はありません')).not.toBeInTheDocument()
    expect(region.queryByText('構成の差分を読み込めませんでした。')).not.toBeInTheDocument()
    if (old) expect(old).toBeInTheDocument()

    const next = previous === 'エラー' ? jsonResponse({}, 404)
      : jsonResponse(configDiffResponse({ items: [{ ...CONFIG_DIFF, new_value: 6 }] }))
    await act(async () => { finish(next) })
    if (previous === 'エラー') {
      expect(region.getByRole('status')).toHaveTextContent('この vCenter は登録されていません。')
    } else {
      expect(region.getByRole('status')).toBeEmptyDOMElement()
      expect(region.getByText('VM の構成・CPU の数: 2 → 6')).toBeInTheDocument()
      expect(region.queryByText(/記録は|CPU の数: 2 → 4/)).not.toBeInTheDocument()
    }
  })

  it('カードには記録をやり直す前の差分だけ注記し、複数対象のときは名前または moid を添える', async () => {
    setup()
    const named = { ...CONFIG_DIFF, entity_name: 'disk-owner', new_value: 6 }
    const unnamed = { ...CONFIG_DIFF, id: 2, entity_name: '', entity_moid: 'vm-other', new_value: 8, observed_at: '2026-03-22T00:20:00Z' }
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: { config_changes: [
      { ...CONFIG_CHANGE, diffs: [named, unnamed], diffs_multiple_targets: true, diffs_first_success_at: '2026-03-22T00:15:00Z' },
      { ...CONFIG_CHANGE, event_ids: [100], diffs: [{ ...named, new_value: 10 }], diffs_multiple_targets: false },
      { ...CONFIG_CHANGE, event_ids: [101], diffs: [{ ...named, new_value: 12 }], diffs_multiple_targets: false },
    ] } }))
    const card = within(await screen.findByRole('region', { name: '構成変更' }))
    expect(card.getByText(/disk-owner.*2 → 6/).closest('li')).toHaveTextContent('記録をやり直す前の値')
    expect(card.getByText(/vm-other.*2 → 8/).closest('li')).not.toHaveTextContent('記録をやり直す前の値')
    expect(card.getByText('VM の構成・CPU の数: 2 → 10')).toBeInTheDocument()
    expect(card.getByText('VM の構成・CPU の数: 2 → 12')).toBeInTheDocument()
  })

  it('差分の切り詰めた値の引用符を整え、空文字と真偽を区別する', async () => {
    setup()
    const diffs = [
      { ...CONFIG_DIFF, old_value: '""', new_value: '"very', truncated: true },
      { ...CONFIG_DIFF, id: 2, attribute_label: '有効', old_value: false, new_value: true },
      { ...DISK_ADDED, old_value: null, new_value: '"fragment', truncated: true },
    ]
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: { config_changes: [{ ...CONFIG_CHANGE, diffs }] } }))
    const card = within(await screen.findByRole('region', { name: '構成変更' }))
    expect(card.getByText('VM の構成・CPU の数: （空） → very（一部を省略）')).toBeInTheDocument()
    expect(card.getByText('VM の構成・有効: いいえ → はい')).toBeInTheDocument()
    expect(card.getByText('fragment（一部を省略）')).toBeInTheDocument()
    expect(card.queryByText('（値の一部を省略）')).not.toBeInTheDocument()
  })

  it('差分の省略された側に印を付け、側を特定できない場合は行末に注記する', async () => {
    setup()
    const numericPrefix = '1234'.repeat(256)
    const diffs = [
      { ...CONFIG_DIFF, attribute_label: '古い値だけ', old_value: String.raw`"a\"b\\c\u3042\u30`, new_value: '"complete"', truncated: true },
      { ...CONFIG_DIFF, id: 2, attribute_label: '両側', old_value: '"old', new_value: '"new', truncated: true },
      { ...CONFIG_DIFF, id: 3, attribute_label: '側が不明', old_value: numericPrefix, new_value: 'false', truncated: true },
      { ...CONFIG_DIFF, id: 4, attribute_label: '新しい値だけ', old_value: '""', new_value: String.raw`"a\"b` + '\\', truncated: true },
    ]
    renderTimeline()
    await answer(0, emptyViewResponse({ highlights: { config_changes: [{ ...CONFIG_CHANGE, diffs }] } }))
    const card = within(await screen.findByRole('region', { name: '構成変更' }))
    expect(card.getByText('VM の構成・古い値だけ: a"b\\cあ（一部を省略） → complete')).toBeInTheDocument()
    expect(card.getByText('VM の構成・両側: old（一部を省略） → new（一部を省略）')).toBeInTheDocument()
    expect(card.getByText(`VM の構成・側が不明: ${numericPrefix} → いいえ`)).toBeInTheDocument()
    expect(card.getByText('（値の一部を省略）').closest('li')?.textContent).toMatch(/の間）（値の一部を省略）$/)
    expect(card.getByText('VM の構成・新しい値だけ: （空） → a"b（一部を省略）')).toBeInTheDocument()
  })

  it('影響範囲は最新のタイムラインの応答を待ち、その期間と最初の兆候を使う', async () => {
    setup()
    const impact = vi.fn((url: string) => jsonResponse({ detail: url }, 404))
    harness.extra.set('/api/inventory/impact?', impact)
    window.history.replaceState(null, '', `/#/timeline?vcenter_id=${VC}&entity_moid=vm-10`)
    renderTimeline()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(impact).not.toHaveBeenCalled()
    await answer(0)
    await within(await screen.findByRole('region', { name: '影響範囲' })).findByText('この vCenter は登録されていません。')
    const params = new URL(impact.mock.calls[0][0], window.location.origin).searchParams
    expect(Object.fromEntries(params)).toEqual({
      vcenter_id: VC,
      entity_moid: 'vm-10',
      from: harness.calls[0].body.from,
      to: harness.calls[0].body.to,
      at: '2026-03-22T00:10:00Z',
    })
    fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'end' } })
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(2))
    const requestedTime = (index: number) => new URL(impact.mock.calls[index][0], window.location.origin).searchParams.get('at')
    expect(requestedTime(1)).toBe(params.get('to'))
    fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'start' } })
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(3))
    expect(requestedTime(2)).toBe(params.get('from'))
    fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'default' } })
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(4))

    fireEvent.click(screen.getByLabelText('イベント'))
    loadDraft()
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(impact).toHaveBeenCalledTimes(4)
    await answer(1, emptyViewResponse())
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(5))
    expect(requestedTime(4)).toBe(harness.calls[1].body.from)
  })

  it.each([true, false])('タイムラインが 422 のときは起点または期間の始まりを使う（起点あり: %s）', async (hasAnchor) => {
    setup()
    const impact = vi.fn((url: string) => jsonResponse({ detail: url }, 404))
    harness.extra.set('/api/inventory/impact?', impact)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + (hasAnchor ? '&anchor=2026-03-22T00:30:00Z' : ''))
    renderTimeline()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(impact).not.toHaveBeenCalled()
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: '出来事が多すぎます。' }, 422))
    })
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(1))
    const at = new URL(impact.mock.calls[0][0], window.location.origin).searchParams.get('at')
    expect(at).toBe(hasAnchor ? '2026-03-22T00:30:00.000Z' : '2026-03-22T00:00:00.000Z')
  })

  it.each([429, 500, 503, 'network'])('タイムラインの %s 失敗では影響範囲を取得せず案内を出す', async (failure) => {
    setup()
    const impact = vi.fn(() => jsonResponse({}))
    harness.extra.set('/api/inventory/impact?', impact)
    if (failure === 'network') {
      vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
        String(input).endsWith('/api/incident-timeline/view')
          ? Promise.reject(new TypeError('通信できません'))
          : harness.fetchMock(input, init),
      ))
    }
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    if (failure !== 'network') {
      const fail = async (index: number) => {
        await waitFor(() => expect(harness.calls).toHaveLength(index + 1))
        await act(async () => {
          harness.calls[index].resolve(jsonResponse({ detail: '読み込みに失敗しました' }, failure, { 'Retry-After': '0' }))
        })
      }
      await fail(0)
      if (failure === 503) await fail(1)
    }
    const section = within(screen.getByRole('region', { name: '影響範囲' }))
    expect(await section.findByRole('status')).toHaveTextContent('タイムラインを読み込めなかったため、影響範囲を出せません')
    expect(impact).not.toHaveBeenCalled()
  })

  it('要求の起点より応答の anchor_utc を優先し、Z のない時刻を UTC として送る', async () => {
    setup()
    const impact = vi.fn((url: string) => jsonResponse({ detail: url }, 404))
    harness.extra.set('/api/inventory/impact?', impact)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&anchor=2026-03-22T00:30:00Z')
    renderTimeline()
    await answer(0, populated({ anchor_utc: '2026-03-22T00:20:00.123456' }))
    expect(harness.calls[0].body.anchor).toBe('2026-03-22T00:30:00.000Z')
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(1))
    expect(new URL(impact.mock.calls[0][0], window.location.origin).searchParams.get('at')).toBe('2026-03-22T00:20:00.123456Z')
  })

  it.each(['start', 'end'])('選択した %s と表示結果を再集計中やタブ移動後も保ち、同じ要求を送らない', async (selection) => {
    setup()
    const impact = vi.fn((url: string) => {
      const at = new URL(url, window.location.origin).searchParams.get('at')
      return jsonResponse({
        target: { moid: 'vm-10', entity_type: 'VirtualMachine', name: 'vm-10' },
        at, status: 'unknown_target', recorded_since: null, last_success_at: null,
        observed_before: null, observed_after: null, groups: [],
      })
    })
    harness.extra.set('/api/inventory/impact?', impact)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    const { rerender } = renderTimeline()
    const select = screen.getByLabelText('影響範囲の時点')
    await answer(0)
    await screen.findByText('この対象の関係の記録がありません。')
    fireEvent.change(select, { target: { value: selection } })
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(2))
    const result = await screen.findByText('この対象の関係の記録がありません。')

    fireEvent.click(screen.getByLabelText('イベント'))
    loadDraft()
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(select).toHaveValue(selection)
    expect(result).toBeInTheDocument()
    expect(impact).toHaveBeenCalledTimes(2)
    await answer(1)
    expect(select).toHaveValue(selection)
    expect(result).toBeInTheDocument()
    expect(impact).toHaveBeenCalledTimes(2)

    const showTab = (active: boolean) => rerender(
      <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} active={active} /></TimeZoneProvider></ThemeProvider>,
    )
    window.history.replaceState(null, '', '/#/settings/vcenters')
    showTab(false)
    expect(screen.getByLabelText('影響範囲の時点')).toBe(select)
    window.history.replaceState(null, '', '/#/timeline')
    showTab(true)
    expect(screen.getByLabelText('影響範囲の時点')).toBe(select)
    expect(select).toHaveValue(selection)
    expect(impact).toHaveBeenCalledTimes(2)

    window.history.replaceState(null, '', FIXED_IMPACT_HASH
      .replace('from=2026-03-22T00:00:00Z', 'from=2026-03-21T23:30:00Z')
      .replace('to=2026-03-22T01:00:00Z', 'to=2026-03-22T01:30:00Z'))
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(harness.calls).toHaveLength(3))
    expect(select).toHaveValue(selection)
    expect(impact).toHaveBeenCalledTimes(2)
    await answer(2)
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(3))
    expect(select).toHaveValue(selection)
    expect(new URL(impact.mock.calls[2][0], window.location.origin).searchParams.get('at'))
      .toBe(selection === 'start' ? '2026-03-21T23:30:00.000Z' : '2026-03-22T01:30:00.000Z')
  })

  it.each([
    [/UserLoginSessionEvent/, '2026-03-22T00:50:00Z'],
    [/VmPoweredOffEvent/, '2026-03-22T00:10:00Z'],
  ])('期間の終わりを選んだ後で起点 %s を付けると既定へ戻る', async (item, anchor) => {
    setup()
    const impact = vi.fn((url: string) => jsonResponse({ detail: url }, 404))
    harness.extra.set('/api/inventory/impact?', impact)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    renderTimeline()
    await answer(0)
    const select = screen.getByLabelText('影響範囲の時点')
    await waitFor(() => expect(select).not.toBeDisabled())
    fireEvent.change(select, { target: { value: 'end' } })
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(2))
    fireEvent.click(await rowButton(item))
    fireEvent.click(within(screen.getByRole('list', { name: '出来事の一覧' })).getByRole('button', { name: 'ここを起点にする' }))
    expect(select).toHaveValue('end')
    await answer(1, populated({ anchor_utc: anchor }))
    expect(select).toHaveValue('default')
    await waitFor(() => expect(impact).toHaveBeenCalledTimes(3))
    expect(new URL(impact.mock.calls[2][0], window.location.origin).searchParams.get('at')).toBe(anchor)
  })

  it('開くと「生成」を押さずに自動で読み込み、完了と件数をライブ領域で知らせる', async () => {
    setup()
    renderTimeline()
    expect(screen.queryByRole('button', { name: /生成/ })).not.toBeInTheDocument()
    expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('読み込み中')
    await answer(0)
    await waitFor(() => expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています。'))
    expect(screen.getByRole('button', { name: '更新' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '直近 1 時間' })).toHaveAttribute('aria-pressed', 'true')
    expect(window.location.hash).toBe('#/timeline?range=1h')
  })

  it('今の表示の条件と表示タイムゾーンを送り、出力中は両方の形式を無効にする', async () => {
    setup()
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    window.history.replaceState(null, '', timelineEntryHash({ at: '2026-03-22T00:30:00Z', entity: 'vm-a' }))
    const createUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:timeline')
    const revokeUrl = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    try {
      let finish!: (response: Response) => void
      const pending = new Promise<Response>((resolve) => { finish = resolve })
      const fetchExport = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(() => pending)
      vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        return url.startsWith('/api/incident-timeline/export?')
          ? fetchExport(url, init)
          : harness.fetchMock(input, init)
      }))
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByLabelText('イベント'))
      loadDraft()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expect(harness.calls[0].body.sources).toContain('event')
      expect(harness.calls[1].body.sources).not.toContain('event')
      const markdown = mainExport().getByRole('button', markdownExport)
      const zip = mainExport().getByRole('button', zipExport)
      fireEvent.click(markdown)
      expect(markdown).toHaveTextContent('出力中…')
      expect(markdown).toBeDisabled()
      expect(zip).toBeDisabled()
      fireEvent.click(markdown)
      fireEvent.click(zip)
      expect(fetchExport).toHaveBeenCalledTimes(1)
      const [path, init] = fetchExport.mock.calls[0]
      expect(path).toBe('/api/incident-timeline/export?format=md&time_zone=Asia%2FTokyo')
      expect(init?.method).toBe('POST')
      const exportBody = JSON.parse(String(init?.body))
      expect(exportBody).toEqual(harness.calls[0].body)
      expect(exportBody).not.toEqual(harness.calls[1].body)
      expect(mainExport().getByRole('status')).toHaveTextContent('出力しています…')
      await act(async () => finish(new Response('# 調査資料', {
        headers: { 'Content-Disposition': 'attachment; filename="timeline-20261124-120000.md"' },
      })))
      expect(mainExport().getByRole('status')).toHaveTextContent('ダウンロードを開始しました')
      expect(createUrl).toHaveBeenCalledWith(expect.any(Blob))
      expect(click.mock.contexts[0]).toHaveProperty('download', 'timeline-20261124-120000.md')
      await vi.advanceTimersByTimeAsync(1)
      expect(revokeUrl).toHaveBeenCalledWith('blob:timeline')
      expect(markdown).toBeEnabled()
    } finally {
      createUrl.mockRestore()
      revokeUrl.mockRestore()
      click.mockRestore()
    }
  })

  it.each([
    [413, 'too large', '出力する結果が大きすぎます。Markdown で出力するか、期間を狭めるか、種別を減らしてください。'],
    [422, [{ loc: ['query', 'time_zone'], msg: '無効です' }], '出力条件を確認してください。time_zone: 無効です'],
    [422, [{ loc: ['query', 'time_zone'] }], '出力条件を確認してください。'],
    [422, '', '出力条件を確認してください。'],
    [429, 'rate limited', '短時間に操作が多すぎます。少し待ってから出力してください。'],
    [503, 'busy', 'サーバが混み合っています。しばらく待ってから出力してください。'],
    [409, '別のタブで利用者が切り替わったため、操作を中止しました。', '別のタブで利用者が切り替わったため、操作を中止しました。'],
  ])('調査資料の出力が %s で失敗すると理由を読み上げる（%j）', async (status, detail, message) => {
    setup()
    const fetchExport = vi.fn(() => jsonResponse({ detail }, status, { 'Retry-After': '0' }))
    harness.extra.set('/api/incident-timeline/export?', fetchExport)
    renderTimeline()
    await answer(0)
    fireEvent.click(mainExport().getByRole('button', zipExport))
    await waitFor(() => expect(mainExport().getByRole('status').textContent).toBe(message))
    expect(fetchExport).toHaveBeenCalledTimes(status === 503 ? 2 : 1)
  })

  it('タイムラインの読み込み前と失敗後は調査資料を出力できない', async () => {
    setup()
    renderTimeline()
    expect(mainExport().getByRole('button', markdownExport)).toBeDisabled()
    expect(mainExport().getByRole('button', zipExport)).toBeDisabled()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => harness.calls[0].resolve(jsonResponse({ detail: '読み込み失敗' }, 422)))
    expect(screen.getByRole('alert')).toHaveTextContent('読み込み失敗')
    expect(mainExport().getByRole('button', markdownExport)).toBeDisabled()
    expect(mainExport().getByRole('button', zipExport)).toBeDisabled()
  })

  it('行に時刻・種別・レベル（文字）・対象・タイトル・抜粋・まとめた件数を出す', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const row = (await rowButton(/VmPoweredOffEvent/)).closest('li')!
    expect(within(row).getByText('警告')).toBeInTheDocument()
    expect(within(row).getByText('イベント')).toBeInTheDocument()
    expect(within(row).getByText('vm-a')).toBeInTheDocument()
    expect(within(row).getByText('vm-a was powered off by operator')).toBeInTheDocument()
    expect(within(row).getByText(/×3（最後 .*12:14:00/)).toBeInTheDocument()
    const alertRow = (await rowButton(/CPU 高負荷: 発火/)).closest('li')!
    expect(within(alertRow).getByText('クリティカル')).toBeInTheDocument()
    expect(within(alertRow).getByText('アラート')).toBeInTheDocument()
  })

  it('時刻は設定したタイムゾーンで表示する（Z の無い時刻も UTC として解釈する）', async () => {
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    setup()
    renderTimeline()
    await answer(0)
    const row = (await rowButton(/VmPoweredOffEvent/)).closest('li')!
    // 00:10 UTC = 09:10 JST
    expect(within(row).getByText(/9:10:00/)).toBeInTheDocument()
    expect(within(row).queryByText(/12:10:00/)).not.toBeInTheDocument()
  })

  it('並び順を切り替えられ、選択は localStorage（旧キー）に覚える', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const titles = () => screen.getAllByRole('listitem').filter((li) => li.classList.contains('timeline-row')).map((li) => li.textContent ?? '')
    expect(titles()[0]).toContain('UserLoginSessionEvent') // 既定は新しい順
    fireEvent.change(screen.getByLabelText('並び順'), { target: { value: 'asc' } })
    expect(titles()[0]).toContain('VmPoweredOffEvent')
    expect(localStorage.getItem('vea.timeline.sort_order')).toBe('asc')
  })

  it('行を開くとメッセージ全文・vCenter・スコア・ガイドが出て、キーボードで開閉できる', async () => {
    setup()
    let guideRequests = 0
    harness.extra.set('/api/event-type-guides', () => {
      guideRequests += 1
      return jsonResponse([
        {
          id: 1,
          event_type: 'VmPoweredOffEvent',
          general_meaning: '電源が切られた',
          typical_causes: '運用操作',
          remediation: '意図したものか確認',
          action_required: false,
        },
      ])
    })
    renderTimeline()
    await answer(0)
    const button = await openFirstRow()
    expect(button).toHaveAttribute('aria-expanded', 'true')
    const region = screen.getByRole('region', { name: /VmPoweredOffEvent の詳細/ })
    expect(region).toHaveTextContent('vm-a was powered off')
    expect(region).toHaveTextContent('by operator')
    expect(region).toHaveTextContent('vc-main')
    expect(region).toHaveTextContent('55')
    await waitFor(() => expect(region).toHaveTextContent('電源が切られた'))
    // ガイドは view ではなく、イベント種別ガイドの一覧（viewer で呼べる）から引く。別の行を開いても取り直さない
    fireEvent.click(await rowButton(/UserLoginSessionEvent/))
    await waitFor(() => expect(screen.getAllByText('この種別のガイドは登録されていません。')).toHaveLength(1))
    expect(guideRequests).toBe(1)
    // 行は <button> なので Tab / Enter / Space で開閉できる。もう一度押すと閉じる
    expect(button.tagName).toBe('BUTTON')
    fireEvent.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'false')
  })

  it('アラートの行はルール名と状態（発火中）を出す', async () => {
    setup()
    renderTimeline()
    await answer(0)
    fireEvent.click(await rowButton(/CPU 高負荷: 発火/))
    const region = screen.getByRole('region', { name: /CPU 高負荷: 発火 の詳細/ })
    expect(region).toHaveTextContent('ルール名')
    expect(region).toHaveTextContent('CPU 高負荷')
    expect(region).toHaveTextContent('発火中')
    // vCenter が無い行にはイベント・ログで開くリンクを出さない
    expect(within(region).queryByRole('link', { name: 'イベント' })).not.toBeInTheDocument()
    expect(within(region).queryByRole('link', { name: 'ログで開く' })).not.toBeInTheDocument()
  })

  it.each([
    ['event_pattern', false],
    ['metric_threshold', true],
  ])('アラート %s の行に対象名を出し、種別に応じて「この対象で絞る」を出す', async (ruleType, canFilter) => {
    setup()
    renderTimeline()
    const response = populated()
    const items = response.items.map((item) => item.kind === 'alert' ? {
      ...item,
      title: '対象ありのアラート',
      entity_name: 'クラスタ A',
      vcenter_id: VC,
      ref: { ...item.ref, alert_rule_type: ruleType, entity_moid: 'domain-c1' },
    } : item)
    await answer(0, { ...response, items })
    const region = await openRow(/対象ありのアラート/)
    expect(region).toHaveTextContent('クラスタ A')
    expect(Boolean(within(region).queryByRole('button', { name: 'この対象で絞る' }))).toBe(canFilter)
  })

  it('「この対象で絞る」は名前と vCenter と moid を使い、URL から同じ条件で開き直せる', async () => {
    setup()
    const { unmount } = renderTimeline()
    await answer(0)
    await openFirstRow()
    fireEvent.click(screen.getByRole('button', { name: 'この対象で絞る' }))
    // 行を開いた（調査の跡がある）ので、すぐ読み直さず下書きに入れ、段 1 で確定を求める（6.4）。
    expect(harness.calls).toHaveLength(1)
    expect(within(investigationSteps()).getByRole('button', { name: /^1 / })).toHaveAttribute('aria-current', 'step')
    const commit = await screen.findByRole('button', { name: 'この条件で読み込む' })
    await waitFor(() => expect(commit).toHaveFocus())
    expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent('対象: 指定なし → vm-a（moid vm-10）')
    loadDraft()
    await answer(1, populated({ items: [] }))
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC, entity_moid: 'vm-10' })
    expect(screen.getByLabelText('対象（ホスト・VM 名）')).toHaveValue('vm-a')
    expect(window.location.hash).toContain('entity=vm-a')
    expect(window.location.hash).toContain(`vcenter_id=${VC}`)
    expect(window.location.hash).toContain('entity_moid=vm-10')
    expect(screen.getByText('moid で一致（vm-10）')).toBeInTheDocument()

    unmount()
    renderTimeline()
    await answer(2)
    expect(harness.calls[2].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC, entity_moid: 'vm-10' })
    expect(screen.getByLabelText('対象（ホスト・VM 名）')).toHaveValue('vm-a')
  })

  it('名前の無い対象のリンクで開き、解除ボタンで moid を外して読み直せる', async () => {
    setup()
    const hash = timelineEntryHash({ at: '2026-03-22T00:30:00Z', vcenterId: VC, entity: null, entityMoid: 'vm-10' })
    window.history.replaceState(null, '', `/${hash}`)
    renderTimeline()
    await answer(0)
    expect(harness.calls[0].body).toMatchObject({ vcenter_id: VC, entity_moid: 'vm-10' })
    expect(harness.calls[0].body).not.toHaveProperty('entity')
    expect(screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })).toHaveValue('')
    expect(screen.getByText('moid で一致（vm-10）')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'moid の指定を外す' }))
    loadDraft()
    await answer(1)
    expect(harness.calls[1].body.vcenter_id).toBe(VC)
    expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
    expect(harness.calls[1].body).not.toHaveProperty('entity')
    expect(window.location.hash).not.toContain('entity_moid')
    expect(screen.queryByText('moid で一致（vm-10）')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'moid の指定を外す' })).not.toBeInTheDocument()
  })

  it('対象欄を編集すると、下書きに書く待ち時間の前に moid の印と解除ボタンを隠し、確定で名前だけで読み込む', async () => {
    setup()
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
    renderTimeline()
    await answer(0)
    const input = screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })
    expect(input).toHaveAccessibleDescription('moid で一致（vm-10）')
    expect(screen.getByRole('button', { name: 'moid の指定を外す' })).toBeInTheDocument()
    fireEvent.change(input, { target: { value: 'vm-b' } })
    expect(screen.queryByText('moid で一致（vm-10）')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'moid の指定を外す' })).not.toBeInTheDocument()
    expect(input).not.toHaveAttribute('aria-describedby')
    expect(harness.calls).toHaveLength(1)
    expect(window.location.hash).toContain('entity_moid=vm-10')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS)
    })
    // 待ち時間のあとも下書きに入るだけで、読み込まない。
    expect(harness.calls).toHaveLength(1)
    expect(within(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).getByText('対象: vm-a（moid vm-10） → vm-b')).toBeVisible()
    loadDraft()
    await answer(1)
    expect(harness.calls[1].body.entity).toBe('vm-b')
    expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
  })

  it.each([
    { label: 'vCenter の無い行', vcenter_id: null, entity_moid: 'vm-10' },
    { label: 'moid の無い行', vcenter_id: VC, entity_moid: null },
  ])('$label は名前で絞る', async ({ vcenter_id, entity_moid }) => {
    setup()
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=old&entity_moid=vm-99`)
    renderTimeline()
    await answer(0, populated({}, { vcenter_id, ref: { event_id: 1, event_type: 'VmPoweredOffEvent', entity_moid } }))
    await openFirstRow()
    fireEvent.click(screen.getByRole('button', { name: 'この対象で絞る' }))
    loadDraft()
    await answer(1)
    expect(harness.calls[0].body.entity_moid).toBe('vm-99')
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC })
    expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
    expect(window.location.hash).not.toContain('entity_moid')
  })

  it('「ここを起点にする」で起点が付き、前後のプリセットと「起点を解除」が出る。起点に最も近い行に目印が付く', async () => {
    setup()
    renderTimeline()
    await answer(0)
    expect(screen.queryByRole('button', { name: '起点を解除' })).not.toBeInTheDocument()
    fireEvent.click(await rowButton(/CPU 高負荷: 発火/))
    fireEvent.click(screen.getByRole('button', { name: 'ここを起点にする' }))
    expect(harness.calls.length).toBe(2)
    // 結果が来るまでは、古い結果の上に新しい起点の目印を描かない
    expect(screen.queryByText('◆ 起点に最も近い')).not.toBeInTheDocument()
    await answer(1, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))
    expect(harness.calls[1].body.anchor).toBe('2026-03-22T00:30:00.000Z')
    expect(window.location.hash).toContain('anchor=2026-03-22T00%3A30%3A00.000Z')
    expect(screen.getByText('◆ 起点に最も近い')).toBeInTheDocument()
    const overview = screen.getByRole('region', { name: '件数の推移' })
    expect(overview.compareDocumentPosition(screen.getByRole('region', { name: '出来事の一覧' }))
      & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '起点の前後 1 時間' }))
    loadDraft()
    expect(harness.calls).toHaveLength(3)
    await answer(2, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))
    expect(harness.calls[2].body).toMatchObject({ from: '2026-03-21T23:30:00.000Z', to: '2026-03-22T01:30:00.000Z' })
    expect(screen.getByText('固定期間: 03/21 23:30 〜 01:30（2時間）', { selector: '.timeline-bar__range-label' })).toBeInTheDocument()
    const clearAnchor = within(screen.getByRole('region', { name: '調査の見出し' })).getByRole('button', { name: '起点を解除' })
    clearAnchor.focus()
    fireEvent.click(clearAnchor)
    await answer(3)
    expect(harness.calls[3].body.anchor).toBeUndefined()
    expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveFocus()
  })

  it('見出しで欄の名前を付け、読み込んだ件数の推移と出来事の一覧に説明を出す', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    renderTimeline()
    const itemsHint = 'イベント・アラート・メトリクスの超過・ログを時刻順に並べます。続けて起きた同じ種類の項目は 1 行にまとめます。行を開くと詳細と操作が出ます。'
    expect(screen.queryByText(itemsHint)).not.toBeInTheDocument()
    await answer(0)

    for (const name of ['件数の推移', '出来事の一覧', '自動で見つけた手掛かり', '絞った対象の影響範囲と変更']) {
      const region = screen.getByRole('region', { name })
      const heading = within(region).getByRole('heading', { level: 3, name })
      expect(heading.id).not.toBe('')
      expect(region).toHaveAttribute('aria-labelledby', heading.id)
    }
    expect(within(screen.getByRole('region', { name: '件数の推移' })).getByText(
      '増えている時間帯を見つけ、クリックやドラッグで期間を絞れます。',
    )).toBeVisible()
    expect(within(screen.getByRole('region', { name: '出来事の一覧' })).getByText(itemsHint)).toBeVisible()
    expect(within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })).getByText(
      '指定した対象（moid）に関係する構成要素、構成の差分、構成変更などを確かめられます。',
    )).toBeInTheDocument()
    const highlights = screen.getByRole('region', { name: '自動で見つけた手掛かり' })
    expect(within(highlights).getByText(/^最初の兆候・影響の大きい対象・障害パターン・構成変更などを自動で抽出します。/)).toBeInTheDocument()
    expect(within(highlights).queryByText(/アラームを選ぶと/)).not.toBeInTheDocument()
    const records = within(screen.getByRole('region', { name: '調査の保存と共有' }))
    const frameHeadings = records.getAllByRole('heading', { level: 3 })
    const frameNames = ['インシデントに記録', '調査資料を出力', 'チャットで分析', 'スナップショット']
    expect(frameHeadings).toHaveLength(frameNames.length)
    frameHeadings.forEach((heading, index) => expect(heading).toHaveAccessibleName(frameNames[index]))
  })

  it('対象を moid で絞ったときだけ「対象の詳細を開く」を出し、直近の期間なら同じ期間を渡す', async () => {
    const detailLink = () => within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
      .queryByRole('link', { name: '対象の詳細を開く' })
    // 固定の期間は渡さない（詳細画面の既定の 24h で開く）
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    const fixed = renderTimeline()
    await answer(0)
    expect(detailLink()).toHaveAttribute('href', `#/entity/${VC}/vm-10`)
    fixed.unmount()

    window.history.replaceState(null, '', `/#/timeline?range=6h&vcenter_id=${VC}&entity_moid=vm%2010`)
    setup()
    const rolling = renderTimeline()
    await answer(0)
    expect(detailLink()).toHaveAttribute('href', `#/entity/${VC}/vm%2010?range=6h`)
    rolling.unmount()

    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}`)
    setup()
    renderTimeline()
    await answer(0)
    expect(detailLink()).toBeNull()
  })

  const after = (a: Element, b: Element) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)
  const groupHeadings = () => {
    const groups = screen.getAllByRole('heading', { level: 2 })
    expect(groups.map((heading) => heading.textContent)).toEqual(['調査条件', '今起きていること（期間に関係なし）', '選んだ期間の出来事', '調査の保存と共有'])
    return groups.slice(1)
  }

  it('期間に関係しない欄と、選んだ期間の欄と、保存と共有を小見出しで分ける', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    renderTimeline()
    await answer(0)

    const [now, period, records] = groupHeadings()
    const conditions = screen.getByRole('region', { name: 'タイムラインの条件' })
    const strip = screen.getByRole('region', { name: '今起きていること（期間に関係なし）' })
    expect(strip).toContainElement(now)
    expect(conditions.nextElementSibling).toBe(strip)
    expect(strip.nextElementSibling).toBe(period)
    const panels = now.nextElementSibling!
    expect(Array.from(panels.children)).toEqual(['現在のアラーム', '実行中のタスク'].map((name) =>
      within(strip).getByText(name, { selector: 'summary strong' }).closest('details'),
    ))
    // 読み込みの状態は固定の見出し、期間の結果は「選んだ期間の出来事」の下に置く。
    expect(screen.getByRole('region', { name: '調査の見出し' })).toContainElement(
      screen.getByRole('status', { name: 'タイムラインの読み込み' }),
    )
    for (const element of [
      screen.getByText('選択期間のアラーム', { selector: 'summary strong' }),
      screen.getByRole('heading', { name: '自動で見つけた手掛かり' }),
      screen.getByRole('region', { name: '件数の推移' }),
      screen.getByRole('region', { name: '出来事の一覧' }),
    ]) {
      expect(after(period, element)).toBe(true)
      expect(after(element, records)).toBe(true)
    }
    expect(screen.getByRole('region', { name: '調査の保存と共有' })).toContainElement(records)
  })

  it('畳んだ調査条件で下書きの期間・起点・対象と警告を確認できる', async () => {
    window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=2026-03-22T00:30:00Z`)
    setup()
    renderTimeline()
    await answer(0)

    const toggle = screen.getByRole('button', { name: '条件を表示' })
    const controls = document.getElementById(toggle.getAttribute('aria-controls')!)!
    const compact = within(toggle.parentElement!)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(controls).toHaveAttribute('data-expanded', 'false')
    expect(compact.queryByText('イベント・アラート・メトリクス・ログ')).not.toBeInTheDocument()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(controls).toHaveAttribute('data-expanded', 'true')
    fireEvent.click(within(controls).getByRole('checkbox', { name: 'ログ' }))
    fireEvent.click(within(controls).getByRole('button', { name: '直近 6 時間' }))
    fireEvent.click(toggle)
    expect(compact.getByText(/^直近 6 時間:/)).toBeInTheDocument()
    expect(compact.getByText('読み込んでいない変更があります')).toBeInTheDocument()
    fireEvent.click(toggle)
    loadDraft()
    fireEvent.click(toggle)
    expect(compact.queryByText('読み込んでいない変更があります')).not.toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(controls).toHaveAttribute('data-expanded', 'false')
    expect(compact.queryByRole('group', { name: '調査条件の要約' })).not.toBeInTheDocument()
    expect(compact.getByText(/^直近 6 時間:/)).toBeInTheDocument()
    expect(compact.getByText(/^起点 /)).toBeInTheDocument()
    expect(compact.getByText(/^対象 .*vm-10/)).toBeInTheDocument()
    expect(compact.queryByText(/イベント・アラート・メトリクス/)).not.toBeInTheDocument()
    const summary = screen.getByRole('group', { name: '調査条件の要約' })
    expect(summary).toHaveTextContent('固定期間: 03/22 00:00 〜 01:00（1時間）')
    expect(summary).toHaveTextContent('種別 すべて')
    await answer(1)
  })

  it.each([500, 422])('読み込みに失敗すると欄ごとに理由を伝え、調査条件へ戻るボタンは 1 つにする（%s）', async (status) => {
    setup()
    renderTimeline()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    const message = '対象の出来事が多すぎて集計できません。期間を短くしてください。'
    await act(async () => harness.calls[0].resolve(jsonResponse({ detail: message }, status)))
    expect(screen.getByRole('alert')).toBeVisible()
    const conditions = screen.getByRole('region', { name: 'タイムラインの条件' })
    for (const name of ['件数の推移', '自動で見つけた手掛かり', '出来事の一覧', '絞った対象の影響範囲と変更']) {
      const region = within(screen.getByRole('region', { name }))
      expect(region.getByText(status === 422 ? new RegExp(message) : /読み込みに失敗したため表示できません/)).toBeVisible()
    }
    const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
    expect(evidence.getByText('手掛かりを読み込めなかったため、候補を出せません。')).toBeVisible()
    const overview = within(screen.getByRole('region', { name: '件数の推移' }))
    const button = overview.getByRole('button', { name: '調査条件へ移動' })
    expect(screen.getAllByRole('button', { name: '調査条件へ移動' })).toEqual([button])
    fireEvent.click(button)
    expect(within(conditions).getByRole('heading', { name: '調査条件' })).toHaveFocus()
  })

  it.each([
    [503, /混み合って/, 'サーバが混み合っているため、候補を出せません。'],
    [429, /短時間に操作が多すぎます/, '短時間に操作が多すぎるため、候補を出せません。'],
  ] as const)(
    '混雑や回数制限（%s）は時間をおくよう案内し、警告の再読み込みボタン 1 つで再試行する',
    async (status, reason, evidenceReason) => {
      setup()
      renderTimeline()
      await waitFor(() => expect(harness.calls).toHaveLength(1))
      await act(async () => harness.calls[0].resolve(jsonResponse({}, status, { 'Retry-After': '1' })))
      const failedCallCount = status === 503 ? 2 : 1
      if (status === 503) {
        await act(async () => vi.advanceTimersByTimeAsync(1100))
        await waitFor(() => expect(harness.calls).toHaveLength(2))
        await act(async () => harness.calls[1].resolve(jsonResponse({}, status)))
      }
      const warning = within(await screen.findByRole('alert'))
      const retry = warning.getByRole('button', { name: '再読み込み' })
      expect(warning.getByText(reason)).toBeVisible()
      for (const name of ['件数の推移', '自動で見つけた手掛かり', '出来事の一覧', '絞った対象の影響範囲と変更']) {
        const region = within(screen.getByRole('region', { name }))
        expect(region.getByText(/時間をおいて再読み込みしてください/)).toHaveTextContent(reason)
      }
      const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
      expect(evidence.getByText(evidenceReason)).toBeVisible()
      expect(screen.getAllByRole('button', { name: '再読み込み' })).toEqual([retry])
      expect(screen.queryByRole('button', { name: '調査条件へ移動' })).not.toBeInTheDocument()
      expect(harness.calls).toHaveLength(failedCallCount)
      // 読み込みの失敗の帯が出ている間は、アラームの欄の失敗（このテストではアラームの要求も失敗する）を読み上げない
      expect(screen.getAllByRole('alert')).toHaveLength(1)
      expect(screen.getAllByText('アラームを取得できませんでした。').length).toBeGreaterThan(0)
      fireEvent.click(retry)
      await answer(failedCallCount)
      expect(document.querySelector('.timeline-error')).toBeNull()
      // 帯が消えたあとも失敗しているアラームの欄は、欄の中で読み上げる（アラームの要求は帯を出さない）
      await waitFor(() => expect(screen.getAllByRole('alert').map((el) => el.textContent).join('')).toMatch(/アラームを取得できませんでした。/))
    },
  )

  it('集計と手掛かりと一覧が空なら、それぞれに理由と期間を見直す操作を出す', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ overview: [bucket('2026-03-22T00:00:00Z')] }))
    for (const [name, reason, action] of [
      ['件数の推移', 'この期間に集計された出来事はありません。', '調査条件へ移動'],
      ['自動で見つけた手掛かり', 'この期間の出来事は 0 件です。', '調査条件へ移動'],
      ['出来事の一覧', 'この期間に出来事はありません。', '期間を広げる'],
    ]) {
      const region = within(screen.getByRole('region', { name }))
      expect(region.getByText(reason, { exact: name !== '自動で見つけた手掛かり' })).toBeVisible()
      expect(region.getByRole('button', { name: action })).toBeVisible()
    }
  })

  it('ログを含む moid だけの結果では、ログが未集計だと分かるように空の理由を表示する', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ overview: [bucket('2026-03-22T00:00:00Z')] }))
    const overview = within(screen.getByRole('region', { name: '件数の推移' }))
    expect(overview.getByText('対象名が無いため、エラーログは集計していません。')).toBeVisible()
    expect(overview.getByText('この条件で表示できる集計はありません。')).toBeVisible()
    const items = within(screen.getByRole('region', { name: '出来事の一覧' }))
    expect(items.getByText(/^ログは集計していません。/)).toBeVisible()
    expect(itemFilterGroup()).toHaveAccessibleDescription('（ログは不明）')
    const clues = within(screen.getByRole('region', { name: '自動で見つけた手掛かり' }))
    const reason = 'ログは取得していません（対象名がないため）。'
    expect(clues.getByText(reason)).toBeVisible()
    openClueComparison()
    expect(clues.getAllByText(reason)).toHaveLength(1)
    expect(clues.queryByText(/ログは集計していません/)).not.toBeInTheDocument()
    expect(screen.queryByText('この期間に出来事はありません。')).not.toBeInTheDocument()
    expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent(/ログ.*集計していません/)
  })

  it.each([
    ['対象名あり', '&entity=esx01', {
      overview: '対象名と同じ表記のログには、別のホストへの対応か、使えない状態の対応が付いているため、エラーログは集計していません。管理者がログのホストの対応を確かめ直してください。',
      clues: 'ログは取得していません（対象名と同じ表記のログのホストの対応が、別のホストのものか、使えない状態のため）。',
      status: 'ログはホストの対応を使えないため集計していません',
      cluesEmpty: 'この条件で表示できる手掛かりはありません。調査条件で期間を見直してください。',
      listEmpty: 'ログは集計していません。この期間に、読み込んだほかの種別の出来事はありません。',
      listAction: '期間を広げる',
    }],
    ['対象名ありでログだけ', '&entity=esx01&sources=log', {
      overview: /^対象名と同じ表記のログには、/,
      clues: /^ログは取得していません（対象名と同じ表記の/,
      status: 'ログはホストの対応を使えないため集計していません',
      cluesEmpty: 'この条件で表示できる手掛かりはありません。調査条件で種別を見直してください。',
      listEmpty: 'ログは集計していません。この条件で一覧に表示できる出来事はありません。',
      listAction: '調査条件へ移動',
    }],
    ['対象名なし', '', {
      overview: '対象名も、使えるログのホストの対応も無いため、エラーログは集計していません。ESXi ホストなら、調査条件で対象名を指定するか、管理者がログのホストの対応を付けてください。',
      clues: 'ログは取得していません（対象名も、使えるログのホストの対応も無いため）。',
      status: 'ログは対象名と使える対応が無く集計していません',
      cluesEmpty: 'この条件で表示できる手掛かりはありません。調査条件で対象を見直してください。',
      listEmpty: 'ログは集計していません。この条件で一覧に表示できる出来事はありません。',
      listAction: '調査条件へ移動',
    }],
  ])('log_scope が none なら、0 件ではなく未集計とし、理由と直し方を書く（%s。Issue #569）', async (_label, entity, text) => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + entity)
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ log_scope: 'none', overview: [bucket('2026-03-22T00:00:00Z')] }))
    const overview = within(screen.getByRole('region', { name: '件数の推移' }))
    expect(overview.getByText(text.overview)).toBeVisible()
    expect(overview.getByText('この条件で表示できる集計はありません。')).toBeVisible()
    const items = within(screen.getByRole('region', { name: '出来事の一覧' }))
    expect(items.getByText(text.listEmpty)).toBeVisible()
    expect(items.getByRole('button', { name: text.listAction })).toBeVisible()
    expect(itemFilterGroup()).toHaveAccessibleDescription(/ログは不明）$/)
    const clues = within(screen.getByRole('region', { name: '自動で見つけた手掛かり' }))
    expect(clues.getByText(text.clues)).toBeVisible()
    expect(clues.getByText(text.cluesEmpty)).toBeVisible()
    expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent(`（${text.status}）`)
    expect(document.body).toHaveFocus()
  })

  it('症状の案内にも理由を出し、条件を変えて読み直す間は、前の結果の条件で理由を決める（Issue #569）', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&entity=esx01&symptom=host-down')
    setup()
    renderTimeline()
    const body = emptyViewResponse({ log_scope: 'none' })
    await answer(0, body)
    const guide = within(screen.getByRole('region', { name: '症状の案内' }))
    expect(guide.getByText('ログはホストの対応を使えないため集計していません')).toBeVisible()
    expect(guide.getByText(/出来事の一覧の「期間を広げる」で/)).toBeVisible()

    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&symptom=host-down')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    const overview = within(screen.getByRole('region', { name: '件数の推移' }))
    expect(overview.getByText(/^対象名と同じ表記のログには、/)).toBeVisible()
    expect(overview.queryByText(/^対象名も、使えるログの/)).not.toBeInTheDocument()

    await answer(1, body)
    expect(overview.getByText(/^対象名も、使えるログの/)).toBeVisible()
    expect(overview.queryByText(/^対象名と同じ表記のログには、/)).not.toBeInTheDocument()
    expect(guide.getByText('ログは対象名と使える対応が無く集計していません')).toBeVisible()
  })

  it.each([
    ['none', '並べられる手掛かりはありません。未判定の項目があります。'],
    ['linked', 'この範囲に並べる手掛かりはありません。'],
  ])('ほかをすべて判定した結果でも、log_scope が %s なら時刻順の並びの文をログの集計の有無で分ける（Issue #569）', async (log_scope, text) => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&entity=esx01')
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({
      log_scope,
      highlights: {
        first_signal: null, top_entities: [], new_event_types: [], detected_patterns: [], detected_patterns_total: 0,
        omitted_patterns: [], config_changes: [], config_changes_total: 0,
      },
    }))
    const card = screen.getByText('手掛かりを時刻の順に並べる').closest('details') as HTMLElement
    expect(card).toHaveTextContent(text)
  })

  it.each(['linked', 'name', 'all'])('log_scope が %s なら、行が無くても未集計と書かない（Issue #569）', async (log_scope) => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&entity=esx01')
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse({ log_scope }))
    expect(screen.getByText('この期間に出来事はありません。')).toBeVisible()
    expect(document.body).not.toHaveTextContent(/集計していません|取得していません/)
  })

  it.each([
    FIXED_IMPACT_HASH + '&entity=vm-a',
    FIXED_IMPACT_HASH.replace('&entity_moid=vm-10', ''),
    FIXED_IMPACT_HASH + '&sources=event',
  ])('ログの種別・moid・空の対象名が揃わないときは未集計と案内しない（%s）', async (hash) => {
    window.history.replaceState(null, '', hash)
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    expect(screen.queryByText(/エラーログは集計していません/)).not.toBeInTheDocument()
    expect(screen.getByText('この期間に出来事はありません。')).toBeVisible()
  })

  it('条件を変えても、前の結果が表示されている間は読み込んだ条件でログの範囲を示す', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&entity=vm-a')
    setup()
    renderTimeline()
    await answer(0)
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(screen.queryByText(/エラーログは集計していません/)).not.toBeInTheDocument()
    await answer(1)
    expect(screen.getByText(/エラーログは集計していません/)).toBeVisible()
  })

  const investigationHeader = () => screen.getByRole('region', { name: '調査の見出し' })
  const investigationSteps = () => within(investigationHeader()).getByRole('list', { name: '調査の手順' })
  const resultNotesToggle = () => within(investigationHeader()).getByRole('button', { name: '詳しく' })

  it('知らせの領域は名前があり、Tab で入って最大 25vh の中をスクロールできる', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const notices = within(investigationHeader()).getByRole('region', { name: '調査の状態の知らせ' })
    expect(notices).toHaveAttribute('tabindex', '0')
    const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const noticeStyle = rules.find((rule) => rule.selectorText === '.timeline-investigation-header__notices')
    expect(noticeStyle?.style.getPropertyValue('max-block-size')).toBe('25vh')
    expect(noticeStyle?.style.overflow).toBe('auto')
    expect(rules.find((rule) => rule.selectorText === '.timeline-notices:not([hidden])')?.style.display).toBe('flex')
  })

  describe('固定された見出しを 1 行に縮める（Issue #546）', () => {
    const expandToggle = () => within(investigationHeader()).queryByRole('button', { name: '調査の見出しの全体を表示' })
    const sentinels = () => {
      const header = investigationHeader()
      const top = header.previousElementSibling
      const bottom = header.nextElementSibling
      expect(top).toHaveClass('timeline-investigation-header__sentinel')
      expect(bottom).toHaveClass('timeline-investigation-header__sentinel')
      return { top: top!, bottom: bottom! }
    }
    const scrollPastHeader = () => fireIntersection(sentinels().bottom, { isIntersecting: false, top: -20 })
    const backToTop = () => fireIntersection(sentinels().top, { isIntersecting: true, top: 10 })
    /** 縮める印と開閉のボタンを除いた見出しの DOM（読み上げの順と中身の元）。 */
    const headerDom = () => {
      const clone = investigationHeader().cloneNode(true) as HTMLElement
      clone.removeAttribute('data-condensed')
      clone.removeAttribute('data-stuck')
      clone.querySelector('.timeline-investigation-header__expand')?.remove()
      return clone.outerHTML
    }

    const originalIntersectionObserver = globalThis.IntersectionObserver
    beforeEach(() => {
      FakeIntersectionObserver.reset()
      vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
    })
    afterEach(() => {
      vi.stubGlobal('IntersectionObserver', originalIntersectionObserver)
    })

    it('固定されたら縮め、押すと全体を開き、ページの上端に戻ると元に戻す。読み上げの順と中身は変えない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const header = investigationHeader()
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).not.toBeInTheDocument()
      const before = headerDom()

      scrollPastHeader()
      expect(header).toHaveAttribute('data-condensed')
      const toggle = expandToggle()!
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      // 開閉のボタンを含む見出しを aria-controls で指さない。
      expect(toggle).not.toHaveAttribute('aria-controls')
      expect(toggle).toHaveAttribute('data-preserve-entry-emphasis')
      // 縮めても DOM から消さない（今いる段・次にすること・状態の知らせは読み上げに残る）。
      expect(headerDom()).toBe(before)
      expect(within(investigationSteps()).getAllByRole('button').filter((b) => b.getAttribute('aria-current') === 'step')).toHaveLength(1)
      expect(within(header).getByRole('group', { name: '次にすること' })).toBeInTheDocument()
      expect(within(header).getByRole('status', { name: 'タイムラインの読み込み' })).toBeInTheDocument()
      // 開閉のボタンは見出しの最後に置き、ほかの要素の読み上げの順を変えない。
      expect(header.lastElementChild).toBe(toggle)

      fireEvent.click(toggle)
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'true')
      // 開いた状態は、スクロールを続けても勝手に閉じない。
      fireIntersection(sentinels().bottom, { isIntersecting: true, top: 40 })
      scrollPastHeader()
      fireIntersection(sentinels().top, { isIntersecting: false, top: -500 })
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'true')

      fireEvent.click(expandToggle()!)
      expect(header).toHaveAttribute('data-condensed')
      fireEvent.click(expandToggle()!)

      backToTop()
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).not.toBeInTheDocument()
      expect(headerDom()).toBe(before)
      // 上端に戻ると開いた状態も解除し、次に固定されたときは縮める。
      scrollPastHeader()
      expect(header).toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'false')
    })

    it('縮んで下端の番兵がまた見えても、上端に戻るまでは縮めたまま（ばたつかない）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      scrollPastHeader()
      fireIntersection(sentinels().bottom, { isIntersecting: true, top: 60 })
      fireIntersection(sentinels().top, { isIntersecting: false, top: -60 })
      expect(investigationHeader()).toHaveAttribute('data-condensed')
    })

    it('読み込みの失敗を出してからは、再読み込みが成功するまで縮めない。開閉のボタンは押せない扱いでエラーを指す', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const header = investigationHeader()
      scrollPastHeader()
      expect(header).toHaveAttribute('data-condensed')
      // 更新が失敗する。
      fireEvent.click(expandToggle()!)
      fireEvent.click(within(header).getByRole('button', { name: '更新', exact: true }))
      fireEvent.click(expandToggle()!)
      await waitFor(() => expect(harness.calls.length).toBe(2))
      await act(async () => {
        harness.calls[1].resolve(jsonResponse({ detail: 'failed' }, 500))
      })
      const alert = await within(header).findByRole('alert')
      expect(header).not.toHaveAttribute('data-condensed')
      const toggle = expandToggle()!
      expect(toggle).not.toBeDisabled()
      expect(toggle).toHaveAttribute('aria-disabled', 'true')
      expect(toggle).not.toHaveAttribute('aria-expanded')
      expect(toggle).toHaveAttribute('aria-describedby', alert.id)
      // 押しても何もしない。
      fireEvent.click(toggle)
      expect(header).not.toHaveAttribute('data-condensed')

      // 再読み込みを始めるとエラーは消えるが、成功するまでは縮めない（縮む・開くを繰り返さない）。
      fireEvent.click(within(alert).getByRole('button', { name: '再読み込み' }))
      await waitFor(() => expect(harness.calls.length).toBe(3))
      expect(within(header).queryByRole('alert')).not.toBeInTheDocument()
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-disabled', 'true')
      expect(expandToggle()).not.toHaveAttribute('aria-describedby')
      await act(async () => {
        harness.calls[2].resolve(jsonResponse(populated()))
      })
      await waitFor(() => expect(header).toHaveAttribute('data-condensed'))
      expect(expandToggle()).not.toHaveAttribute('aria-disabled')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'false')
    })

    it('読み込みの失敗を出している間に固定されても縮めない', async () => {
      setup()
      renderTimeline()
      await waitFor(() => expect(harness.calls.length).toBeGreaterThan(0))
      await act(async () => {
        harness.calls[0].resolve(jsonResponse({ detail: 'failed' }, 500))
      })
      await within(investigationHeader()).findByRole('alert')
      scrollPastHeader()
      expect(investigationHeader()).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-disabled', 'true')
    })

    it('縮めるときは見た目だけを隠し（display・visibility を使わない）、動きを付けない', () => {
      const rules = timelineStyles().flatMap((rule) => rule instanceof CSSMediaRule ? Array.from(rule.cssRules) : [rule])
        .filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule && rule.selectorText.includes('[data-condensed]'))
      expect(rules.length).toBeGreaterThan(0)
      const hiding = rules.filter((rule) => rule.style.getPropertyValue('clip-path') === 'inset(50%)')
      expect(hiding.length).toBeGreaterThan(0)
      for (const rule of rules) {
        expect(rule.style.getPropertyValue('display'), rule.selectorText).not.toBe('none')
        expect(rule.style.getPropertyValue('visibility'), rule.selectorText).not.toBe('hidden')
        expect(rule.style.getPropertyValue('transition'), rule.selectorText).toBe('')
        expect(rule.style.getPropertyValue('animation'), rule.selectorText).toBe('')
      }
    })

    /** 見出しの外の、焦点を置ける要素。 */
    const outside = () => screen.getByRole('heading', { name: '出来事の一覧', exact: true })
    const nextFrame = () => act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))

    it('隠した操作へ焦点が入ったら（移り方を問わず）全体を見せ、焦点が見出しの外へ移り終えてから縮め直す', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const header = investigationHeader()
      scrollPastHeader()
      expect(header).toHaveAttribute('data-condensed')
      // 縮めても見えている開閉のボタンへ移っただけでは開かない。
      act(() => expandToggle()!.focus())
      expect(header).toHaveAttribute('data-condensed')
      // 縮めて隠した「更新」へ移ると開き、開閉のボタンも開いた状態を伝える。
      const refresh = within(header).getByRole('button', { name: '更新', exact: true })
      act(() => refresh.focus())
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'true')
      // 見出しの中で焦点が移る間は開いたまま。
      act(() => expandToggle()!.focus())
      await nextFrame()
      expect(header).not.toHaveAttribute('data-condensed')
      // 見出しの外へ移っても、その描画のうちは縮めない（焦点の戻しの途中で高さを 2 回変えない）。
      const heading = outside()
      heading.tabIndex = -1
      act(() => heading.focus())
      expect(header).not.toHaveAttribute('data-condensed')
      await nextFrame()
      expect(header).toHaveAttribute('data-condensed')

      // 開いている間に開閉のボタンを押すと、焦点を開閉のボタンへ移して縮める（固定して開いたままにはしない）。
      act(() => refresh.focus())
      expect(header).not.toHaveAttribute('data-condensed')
      fireEvent.click(expandToggle()!)
      expect(expandToggle()).toHaveFocus()
      expect(header).toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'false')
    })

    it('読み込みの知らせ（statusRef）へ焦点が移されても開く', async () => {
      setup()
      renderTimeline()
      await answer(0)
      scrollPastHeader()
      const status = within(investigationHeader()).getByRole('status', { name: 'タイムラインの読み込み' })
      act(() => status.focus())
      expect(investigationHeader()).not.toHaveAttribute('data-condensed')
    })

    it('ウィンドウを切り替えて焦点が外れても縮め直さない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const header = investigationHeader()
      scrollPastHeader()
      act(() => within(header).getByRole('button', { name: '更新', exact: true }).focus())
      expect(header).not.toHaveAttribute('data-condensed')
      const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(false)
      try {
        act(() => (document.activeElement as HTMLElement).blur())
        await nextFrame()
        await nextFrame()
        expect(header).not.toHaveAttribute('data-condensed')
      } finally {
        hasFocus.mockRestore()
      }
    })

    it('隠す部分に焦点があるまま固定されたら、縮めない（見えない 1px に焦点を残さない）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const header = investigationHeader()
      act(() => within(header).getByRole('button', { name: '更新', exact: true }).focus())
      scrollPastHeader()
      expect(header).not.toHaveAttribute('data-condensed')
      expect(expandToggle()).toHaveAttribute('aria-expanded', 'true')
      // 焦点が見出しの外へ出たら縮める。
      const heading = outside()
      heading.tabIndex = -1
      act(() => heading.focus())
      await nextFrame()
      expect(header).toHaveAttribute('data-condensed')
    })
  })

  it.each(['注記の文', '読み込んだ条件'])('「詳しく」は同じ結果で開いたまま、%sが変わると閉じる', async (change) => {
    setup()
    renderTimeline()
    const response = populated({ truncated: true, total_items: 500, omitted_sources: [{ source: 'log', reason: 'limit' }] })
    await answer(0, response)
    fireEvent.click(resultNotesToggle())
    expect(resultNotesToggle()).toHaveAttribute('aria-expanded', 'true')
    const refresh = () => fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
    refresh()
    await answer(1, response)
    expect(resultNotesToggle()).toHaveAttribute('aria-expanded', 'true')

    if (change === '読み込んだ条件') {
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await answer(2, response)
    } else {
      refresh()
      await answer(2, { ...response, total_items: 600 })
    }
    expect(resultNotesToggle()).toHaveAttribute('aria-expanded', 'false')
    expect(within(investigationHeader()).queryByRole('region', { name: '表示結果の注記' })).not.toBeInTheDocument()
  })

  it('読み込み中は起点の要約と解除を揃え、畳んだ欄では編集中の起点を出す', async () => {
    const anchor = '2026-03-22T00:30:00Z'
    window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${anchor}`)
    setup()
    renderTimeline()
    await answer(0, populated({ anchor_utc: anchor }))
    const header = within(investigationHeader())
    const summary = header.getByRole('group', { name: '調査条件の要約' })
    const compact = screen.getByRole('button', { name: '条件を表示' }).parentElement!
    fireEvent.click(header.getByRole('button', { name: '起点を解除' }))
    expect(header.getByRole('button', { name: '起点を解除' })).toBeVisible()
    expect(within(summary).getByText(/^起点 /)).toBeVisible()
    expect(within(compact).queryByText(/^起点 /)).not.toBeInTheDocument()
    await answer(1)
    expect(header.queryByRole('button', { name: '起点を解除' })).not.toBeInTheDocument()
    expect(within(summary).queryByText(/^起点 /)).not.toBeInTheDocument()

    fireEvent.click(await rowButton(/CPU 高負荷: 発火/))
    fireEvent.click(screen.getByRole('button', { name: 'ここを起点にする' }))
    expect(header.queryByRole('button', { name: '起点を解除' })).not.toBeInTheDocument()
    expect(within(summary).queryByText(/^起点 /)).not.toBeInTheDocument()
    expect(within(compact).getByText(/^起点 /)).toBeVisible()
    await answer(2, populated({ anchor_utc: anchor }))
    expect(header.getByRole('button', { name: '起点を解除' })).toBeVisible()
    expect(within(summary).getByText(/^起点 /)).toBeVisible()
  })

  it('段の名前を押すと見出しに移り、選んだ段だけを現在地にする', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    const steps = investigationSteps()
    const current = () => steps.querySelectorAll('button[aria-current="step"]')
    const first = within(steps).getByRole('button', { name: /^1 範囲を決める/ })
    expect(Array.from(current())).toEqual([first])
    const styles = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const stepName = first.querySelector('.timeline-investigation-header__step-name')!
    expect(styles.some((rule) => first.closest('li')?.matches(rule.selectorText) &&
      rule.style.borderColor === 'var(--color-accent-text)')).toBe(true)
    expect(styles.some((rule) => stepName.matches(rule.selectorText) &&
      rule.style.getPropertyValue('text-decoration') === 'underline')).toBe(true)

    const before = window.location.hash
    for (const [name, heading] of [
      ['3 出来事で確かめる', '出来事の一覧'],
      ['4 記録して共有', '調査の保存と共有'],
      ['2 手掛かりを見つける', '件数の推移'],
      ['1 範囲を決める', '調査条件'],
    ]) {
      const button = within(steps).getByRole('button', { name: new RegExp(`^${name}`) })
      fireEvent.click(button)
      expect(Array.from(current())).toEqual([button])
      const target = screen.getByRole('heading', { name: heading, exact: true })
      expect(target).toHaveFocus()
      expect(target).toHaveAttribute('tabindex', '-1')
    }
    expect(window.location.hash).toBe(before)
    expect(harness.calls).toHaveLength(1)
  })

  it('段を行き来しても、強調・開いた行・手掛かりのタブ・一覧の絞り込みを保つ', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
    fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
    openClueComparison()
    const filter = itemFilterButton('重大・エラー・警告（2）')
    fireEvent.click(filter)
    for (const name of ['2 手掛かりを見つける', '4 記録して共有', '1 範囲を決める', '3 出来事で確かめる']) {
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: new RegExp(`^${name}`) }))
      expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:1'])
      expect(await rowButton(/VmPoweredOffEvent/)).toHaveAttribute('aria-expanded', 'true')
      expect(screen.getByRole('tab', { name: /^初出と平常比較/ })).toHaveAttribute('aria-selected', 'true')
      expect(filter).toHaveAttribute('aria-pressed', 'true')
    }
  })

  it('移動ボタンを段ごとに置き、押したボタンの段を現在地にする', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&anchor=2026-03-22T00:30:00Z')
    setup()
    renderTimeline()
    await answer(0, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))

    const steps = investigationSteps()
    const [, find, confirm] = within(steps).getAllByRole('listitem')
    expect(within(confirm).getByRole('button', { name: '起点付近へ移動' })).toBeVisible()
    expect(within(find).getByRole('button', { name: '件数の推移を見る' })).toBeVisible()
    for (const [name, destination, stepIndex] of [
      ['手掛かりを見る', '自動で見つけた手掛かり', 1],
      ['出来事の一覧を見る', '出来事の一覧', 2],
      ['影響範囲と変更を見る', '絞った対象の影響範囲と変更', 2],
      ['保存と共有へ', '調査の保存と共有', 3],
    ] as const) {
      const step = within(steps).getAllByRole('listitem')[stepIndex]
      fireEvent.click(within(step).getByRole('button', { name }))
      expect(screen.getByRole('heading', { name: destination, exact: true })).toHaveFocus()
      expect(steps.querySelector('button[aria-current="step"]')).toBe(within(step).getAllByRole('button')[0])
    }
    fireEvent.click(within(investigationHeader()).getByRole('button', { name: '調査条件を変える' }))
    expect(screen.getByRole('heading', { name: '調査条件' })).toHaveFocus()
    expect(within(steps).getByRole('button', { name: /^1 範囲を決める/ })).toHaveAttribute('aria-current', 'step')
    expect(screen.getByRole('button', { name: '条件を閉じる', exact: true })).toHaveAttribute('aria-expanded', 'true')
  })

  it('1023px 以下の段別の移動先メニューを開閉できる', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const rules = timelineStyles()
    const menuRules = rules.find((rule): rule is CSSMediaRule => rule instanceof CSSMediaRule &&
      rule.conditionText === '(max-width: 1023px)' &&
      rule.cssText.includes('.timeline-investigation-header__menu'))
    expect(menuRules?.cssText).toMatch(/\.timeline-investigation-header__destinations\s*\{\s*display: none/)
    expect(menuRules?.cssText).toMatch(/\.timeline-investigation-header__menu\s*\{\s*display: block/)

    const summary = within(investigationHeader()).getByText('移動先', { selector: 'summary' })
    const menu = summary.closest('details')!
    const openMenu = () => {
      menu.open = true
      fireEvent(menu, new Event('toggle'))
      expect(within(menu).getByRole('region', { name: '2 手掛かりを見つける' })).toContainElement(
        within(menu).getByRole('button', { name: '手掛かりを見る' }),
      )
      expect(within(menu).getByRole('region', { name: '3 出来事で確かめる' })).toContainElement(
        within(menu).getByRole('button', { name: '出来事の一覧を見る' }),
      )
      return within(within(menu).getByRole('region', { name: '4 記録して共有' })).getByRole('button', { name: '保存と共有へ' })
    }
    const destination = openMenu()
    destination.focus()
    fireEvent.keyDown(destination, { key: 'Escape' })
    expect(menu.open).toBe(false)
    expect(summary).toHaveFocus()

    openMenu()
    fireEvent.pointerDown(document.body)
    expect(menu.open).toBe(false)

    // ポインターで選ぶとき、メニュー内にフォーカスが入らない場合も閉じる。
    within(investigationSteps()).getByRole('button', { name: /^1 範囲を決める/ }).focus()
    fireEvent.click(openMenu())
    expect(menu.open).toBe(false)
    expect(screen.getByRole('heading', { name: '調査の保存と共有' })).toHaveFocus()
    expect(within(investigationSteps()).getByRole('button', { name: /^4 記録して共有/ })).toHaveAttribute('aria-current', 'step')
  })

  it('768px 以下では現在の段を押して全段と移動先を選べ、次にすることの全文も開ける', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(768)
      setup()
      renderTimeline()
      await answer(0)
      const header = within(investigationHeader())
      const summary = header.getByLabelText(/^調査の手順 2 手掛かりを見つける/, { selector: 'summary' })
      const menu = summary.closest('details')!
      expect(header.queryByRole('list', { name: '調査の手順' })).not.toBeInTheDocument()
      menu.open = true
      fireEvent(menu, new Event('toggle'))
      const steps = within(menu).getByRole('list', { name: '調査の手順' })
      expect(within(steps).getAllByRole('listitem')).toHaveLength(4)
      expect(within(steps).getByRole('button', { name: /^2 手掛かりを見つける/ })).toHaveAttribute('aria-current', 'step')
      fireEvent.click(within(steps).getByRole('button', { name: /^4 記録して共有/ }))
      expect(menu.open).toBe(false)
      expect(screen.getByRole('heading', { name: '調査の保存と共有' })).toHaveFocus()
      expect(summary).toHaveTextContent('4 記録して共有')
      const next = within(header.getByRole('group', { name: '次にすること' }))
      const explain = next.getByRole('button', { name: '次にすること' })
      const text = document.getElementById(explain.getAttribute('aria-controls')!)!
      expect(text).not.toBeVisible()
      expect(explain).toHaveAttribute('aria-describedby', text.id)
      expect(explain).toHaveAccessibleDescription(text.textContent!)
      expect(explain).toHaveAttribute('title', text.textContent!)
      fireEvent.click(explain)
      expect(explain).toHaveAttribute('aria-expanded', 'true')
      expect(document.getElementById(explain.getAttribute('aria-controls')!)).toBeVisible()
      fireEvent.keyDown(explain, { key: 'Escape' })
      expect(explain).toHaveAttribute('aria-expanded', 'false')
      setViewportWidth(769)
      expect(header.getByRole('list', { name: '調査の手順' })).toBeVisible()
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('狭い見出しで詳しくを開いた高さを再測定し、1 列の移動先の余白に反映する', async () => {
    const originalWidth = window.innerWidth
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly resize: () => void) {}
      observe(target: Element) { observers.set(target, this.resize) }
      disconnect() {}
    })
    try {
      setViewportWidth(390)
      setup()
      renderTimeline()
      await answer(0, populated({ truncated: true, total_items: 500, omitted_sources: [{ source: 'log', reason: 'limit' }] }))
      const header = investigationHeader()
      const panel = header.closest<HTMLElement>('.timeline-panel')!
      const height = vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 350, 245))
      act(() => observers.get(header)?.())
      expect(panel.style.getPropertyValue('--timeline-header-height')).toBe('245px')
      fireEvent.click(resultNotesToggle())
      expect(within(header).getByRole('region', { name: '表示結果の注記' })).toBeVisible()
      height.mockReturnValue(new DOMRect(0, 44, 350, 325))
      fireEvent.scroll(window)
      act(() => observers.get(header)?.())
      const heading = screen.getByRole('heading', { name: '調査条件' })
      const scroll = vi.spyOn(heading, 'scrollIntoView').mockImplementation(() => {
        expect(heading).toHaveFocus()
        expect(panel.style.getPropertyValue('--timeline-header-height')).toBe('325px')
      })
      fireEvent.click(within(header).getByRole('button', { name: '調査条件を変える' }))
      expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
      expect(document.documentElement.style.getPropertyValue('--timeline-page-scroll-padding')).toBe('')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('768px 以下で件数の推移だけを横スクロールさせる', () => {
    const rules = timelineStyles().filter((rule): rule is CSSMediaRule => rule instanceof CSSMediaRule &&
      rule.conditionText === '(max-width: 768px)').flatMap((rule) => Array.from(rule.cssRules))
      .filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const style = (selector: string) => rules.find((rule) => rule.selectorText.includes(selector))?.style
    expect(style('.timeline-overview__scroll')?.getPropertyValue('overflow-x')).toBe('auto')
    expect(style('.timeline-overview__plot')?.getPropertyValue('min-inline-size')).toBe('768px')
  })

  it('狭い画面で勧める操作の全文を、案内と補助ボタンとは別の全幅の行に置く', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(390)
      setup()
      renderTimeline()
      await answer(0)
      const next = within(investigationHeader()).getByRole('group', { name: '次にすること' })
      const action = within(next).getByRole('button', { name: '件数の推移を見る' })
      const toggle = within(next).getByRole('button', { name: '次にすること' })
      expect(action).toHaveTextContent(/^件数の推移を見る$/)
      expect(action.parentElement).toBe(next)
      expect(after(action, toggle)).toBe(true)
      const mobile = timelineStyles().filter((rule): rule is CSSMediaRule => rule instanceof CSSMediaRule &&
        rule.conditionText === '(max-width: 768px)').flatMap((rule) => Array.from(rule.cssRules))
        .filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
      expect(mobile.find((rule) => action.matches(rule.selectorText) && rule.style.gridColumn === '1 / -1')?.style.gridRow).toBe('1')
      expect(mobile.find((rule) => rule.selectorText === '.timeline-investigation-header')?.style.gridTemplateColumns).toBe('minmax(0, 1fr)')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it.each([
    ['読み込み中', '結果が出ると、次にすることをここに示します。'],
    ['失敗', '結果を読み込めませんでした。時間をおいて、状態の知らせの「再読み込み」で読み込み直します。'],
    ['段 3 で行を勧める', '一覧の行を開き、内容と前後の出来事を確かめます。'],
  ])('狭い画面で勧めるボタンが無いときは案内を直接表示する（%s）', async (state, guidance) => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(390)
      setup()
      renderTimeline()
      const header = within(investigationHeader())
      if (state === '失敗') {
        await waitFor(() => expect(harness.calls).toHaveLength(1))
        await act(async () => { harness.calls[0].resolve(jsonResponse({ detail: '読み込み失敗' }, 500)) })
        await header.findByRole('alert')
      } else if (state === '段 3 で行を勧める') {
        await answer(0)
        const menu = header.getByText(/手掛かりを見つける/).closest('details')!
        menu.open = true
        fireEvent(menu, new Event('toggle'))
        fireEvent.click(within(menu).getByRole('button', { name: /^3 出来事で確かめる/ }))
      }
      const next = header.getByRole('group', { name: '次にすること' })
      const text = within(next).getByText(guidance, { selector: 'p[title]' })
      expect(text).toBeVisible()
      expect(text).toHaveAttribute('title', guidance)
      expect(within(next).queryByRole('button', { name: '次にすること' })).not.toBeInTheDocument()
      const mobile = timelineStyles().filter((rule): rule is CSSMediaRule => rule instanceof CSSMediaRule &&
        rule.conditionText === '(max-width: 768px)').flatMap((rule) => Array.from(rule.cssRules))
        .filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
      const firstRow = mobile.find((rule) => text.matches(rule.selectorText) && rule.style.gridColumn === '1 / -1')
      expect(firstRow?.style.gridRow).toBe('1')
      expect(mobile.some((rule) => text.matches(rule.selectorText) && rule.style.position === 'absolute')).toBe(false)
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it.each([[769, 768], [1280, 390]])('%spx から %spx へ狭めて段のボタンが外れたら、段のメニューへフォーカスを移す', async (from, to) => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(from)
      setup()
      renderTimeline()
      await answer(0)
      investigationSteps().querySelector<HTMLElement>('[aria-current="step"]')!.focus()
      setViewportWidth(to)
      const summary = within(investigationHeader()).getByLabelText(/^調査の手順 2 手掛かりを見つける/, { selector: 'summary' })
      expect(summary).toHaveFocus()
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('768px から 769px へ広げて開いたメニューの項目が外れたら、現在の段へフォーカスを移す', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(768)
      setup()
      renderTimeline()
      await answer(0)
      const summary = within(investigationHeader()).getByLabelText(/^調査の手順 2 手掛かりを見つける/, { selector: 'summary' })
      const menu = summary.closest('details')!
      menu.open = true
      fireEvent(menu, new Event('toggle'))
      within(menu).getByRole('button', { name: '手掛かりを見る' }).focus()
      setViewportWidth(769)
      expect(investigationSteps().querySelector('[aria-current="step"]')).toHaveFocus()
      expect(menu.open).toBe(false)
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it.each([[390, 'summary'], [769, 'summary'], [1280, 'destination']] as const)(
    '幅 %spx の %s が幅変更で隠れてもフォーカスが残るときは、現在の段へ移す',
    async (from, control) => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(from)
        setup()
        renderTimeline()
        await answer(0)
        const header = investigationHeader()
        const focused = control === 'destination'
          ? within(investigationSteps()).getByRole('button', { name: '手掛かりを見る' })
          : header.querySelector<HTMLElement>('.timeline-investigation-header__menu > summary')!
        const to = from === 1280 ? 1023 : 1280
        // happy-dom はメディアクエリでフォーカスが残った状態の寸法を計算しない。
        if (from === 769) {
          vi.spyOn(focused, 'getClientRects').mockReturnValue({ length: 0 } as DOMRectList)
        } else {
          Object.defineProperty(focused, 'checkVisibility', { value: () => window.innerWidth !== to })
        }
        focused.focus()
        expect(focused).toHaveFocus()
        setViewportWidth(to)
        expect(focused.isConnected).toBe(true)
        expect(investigationSteps().querySelector('[aria-current="step"]')).toHaveFocus()
      } finally {
        setViewportWidth(originalWidth)
      }
    },
  )

  it.each([['表示中', false], ['非表示になった直後', true]] as const)(
    '段のメニューのフォーカスが外れたら、幅変更で隠れた場合だけ現在の段へ戻す（%s）',
    async (_when, hiddenBeforeBlur) => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(390)
        setup()
        renderTimeline()
        await answer(0)
        const summary = investigationHeader().querySelector<HTMLElement>('.timeline-investigation-header__menu > summary')!
        let visible = true
        Object.defineProperty(summary, 'checkVisibility', { value: () => visible })
        summary.focus()
        expect(summary).toHaveFocus()
        // Chrome が resize の通知より前に、隠れた summary からフォーカスを外す順番も再現する。
        visible = !hiddenBeforeBlur
        summary.blur()
        expect(document.body).toHaveFocus()
        await Promise.resolve()
        visible = false
        setViewportWidth(1280)
        expect(hiddenBeforeBlur ? investigationSteps().querySelector('[aria-current="step"]') : document.body).toHaveFocus()
      } finally {
        setViewportWidth(originalWidth)
      }
    },
  )

  it.each([
    ['次にすること', 'フォーカスを残した', false],
    ['件数の推移を見る', 'フォーカスを残した', false],
    ['詳しく', 'フォーカスを残した', false],
    ['次にすること', '見えている間にフォーカスを外した', true],
  ] as const)(
    '狭い見出しの「%s」が読み込み失敗で消えたら、フォーカスを残した場合だけ状態へ移す（%s）',
    async (name, _when, releasedByUser) => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(390)
        setup()
        renderTimeline()
        await answer(0, populated({ truncated: true, total_items: 500, omitted_sources: [{ source: 'log', reason: 'limit' }] }))
        const header = within(investigationHeader())
        const control = header.getByRole('button', { name, exact: true })
        fireEvent.click(header.getByRole('button', { name: '更新' }))
        control.focus()
        expect(control).toHaveFocus()
        if (releasedByUser) {
          control.blur()
          expect(document.body).toHaveFocus()
          await Promise.resolve()
        }
        const removal = blurFocusedControlBeforeRemoval(control)
        try {
          await act(async () => { harness.calls[1].resolve(jsonResponse({ detail: '読み込み失敗' }, 500)) })
        } finally {
          removal.restore()
        }
        if (releasedByUser) {
          expect(removal.blurredWhileConnected).not.toHaveBeenCalled()
        } else {
          expect(removal.blurredWhileConnected).toHaveBeenCalledExactlyOnceWith(true)
        }
        await header.findByRole('alert')
        expect(control).not.toBeInTheDocument()
        expect(releasedByUser ? document.body : header.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveFocus()
      } finally {
        setViewportWidth(originalWidth)
      }
    },
  )

  it.each(['最後までフォーカス', 'ウィンドウを離れる', '更新ボタンから移る'])(
    '幅を変えずに読み直して「詳しく」が消えたら状態へフォーカスを移す（%s）',
    async (beforeRemoval) => {
      setup()
      renderTimeline()
      await answer(0, populated({ truncated: true, total_items: 500, omitted_sources: [{ source: 'log', reason: 'limit' }] }))
      const header = within(investigationHeader())
      const control = header.getByRole('button', { name: '詳しく', exact: true })
      const refresh = header.getByRole('button', { name: '更新' })
      fireEvent.click(refresh)
      if (beforeRemoval === '更新ボタンから移る') refresh.focus()
      control.focus()
      if (beforeRemoval === 'ウィンドウを離れる') {
        // focusout の通知後も、文書内の activeElement は同じ操作を指す。
        fireEvent.focusOut(control)
      }
      // 先に発生した focusout の判定を済ませてから、読み込み結果を描画する。
      await Promise.resolve()
      expect(control).toHaveFocus()
      const removal = blurFocusedControlBeforeRemoval(control)
      try {
        await answer(1)
      } finally {
        removal.restore()
      }
      expect(removal.blurredWhileConnected).toHaveBeenCalledExactlyOnceWith(true)
      expect(control).not.toBeInTheDocument()
      expect(header.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveFocus()
    },
  )

  it('狭い画面で開いた案内はトグルが消え、同じ文のトグルが戻っても閉じている', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(390)
      setup()
      renderTimeline()
      await answer(0)
      const header = within(investigationHeader())
      const toggle = () => header.getByRole('button', { name: '次にすること', exact: true })
      const text = toggle().getAttribute('title')
      fireEvent.click(toggle())
      expect(toggle()).toHaveAttribute('aria-expanded', 'true')
      fireEvent.click(header.getByRole('button', { name: '更新' }))
      await act(async () => { harness.calls[1].resolve(jsonResponse({ detail: '読み込み失敗' }, 500)) })
      await header.findByRole('alert')
      expect(header.queryByRole('button', { name: '次にすること', exact: true })).not.toBeInTheDocument()
      fireEvent.click(header.getByRole('button', { name: '再読み込み', exact: true }))
      await answer(2)
      expect(toggle()).toHaveAttribute('title', text)
      expect(toggle()).toHaveAttribute('aria-expanded', 'false')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('768px をまたいでも、見出しに残る更新ボタンのフォーカスはそのままにする', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(769)
      setup()
      renderTimeline()
      await answer(0)
      const refresh = within(investigationHeader()).getByRole('button', { name: '更新' })
      refresh.focus()
      for (const width of [768, 769]) {
        setViewportWidth(width)
        expect(refresh).toHaveFocus()
      }
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('768px をまたいだら、作り直した主操作から現在の段へ移すが見出しの外のフォーカスは奪わない', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(769)
      setup()
      renderTimeline()
      await answer(0)
      const outside = screen.getByRole('combobox', { name: '並び順' })
      const header = within(investigationHeader())
      const next = within(header.getByRole('group', { name: '次にすること' }))
      outside.focus()
      setViewportWidth(768)
      expect(outside).toHaveFocus()
      next.getByRole('button', { name: '件数の推移を見る' }).focus()
      window.addEventListener('resize', () => outside.focus(), { once: true })
      setViewportWidth(769)
      expect(outside).toHaveFocus()

      next.getByRole('button', { name: '件数の推移を見る' }).focus()
      setViewportWidth(768)
      expect(header.getByLabelText(/^調査の手順 2 手掛かりを見つける/, { selector: 'summary' })).toHaveFocus()
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('2 列の幅では 3 つの移動先がある段を広くし、ボタンの左右の余白を詰める', () => {
    const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const steps = rules.find((rule) => rule.selectorText === '.timeline-investigation-header__steps')
    expect(steps?.style.getPropertyValue('grid-template-columns')).toContain('minmax(0, 2.25fr)')
    const destination = rules.find((rule) => rule.selectorText === '.timeline-investigation-header .timeline-investigation-header__destinations .btn')
    expect(destination?.style.getPropertyValue('padding-inline')).toBe('var(--spacing-1)')
  })

  it('移動先へ先にフォーカスを移し、再計測したタブと調査の見出しの高さをスクロール余白に使う', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly resize: () => void) {}
      observe(element: Element) { observers.set(element, this.resize) }
      disconnect() {}
    })
    render(
      <div className="app">
        <div className="tabs" data-testid="tabs" />
        <ThemeProvider>
          <TimeZoneProvider>
            <TimelinePanel onError={onError} />
          </TimeZoneProvider>
        </ThemeProvider>
      </div>,
    )
    await answer(0)

    const navigation = screen.getByRole('region', { name: '調査の見出し' })
    const headerStyle = timelineStyles().find((rule): rule is CSSStyleRule =>
      rule instanceof CSSStyleRule && rule.selectorText === '.timeline-investigation-header')
    expect(headerStyle?.style.position).toBe('sticky')
    expect(headerStyle?.style.top).toBe('var(--timeline-tabs-height)')
    const tabs = screen.getByTestId('tabs')
    const panel = navigation.parentElement!
    vi.spyOn(navigation, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 52, 1280, 169.5))
    Object.defineProperty(tabs, 'offsetHeight', { value: 52 })
    act(() => observers.get(navigation)!())
    expect(observers.has(tabs)).toBe(true)
    expect(panel.style.getPropertyValue('--timeline-tabs-height')).toBe('52px')
    expect(panel.style.getPropertyValue('--timeline-header-height')).toBe('170px')

    // happy-dom は配置を計算しないので、スクロール先に効く CSS 規則を検査する。
    const scrollRules = timelineStyles().filter((rule): rule is CSSStyleRule =>
      'selectorText' in rule && 'style' in rule && Boolean(rule.style.getPropertyValue('scroll-margin-top')),
    )
    for (const [button, target] of [
      ['件数の推移を見る', screen.getByRole('heading', { name: '件数の推移' })],
      ['手掛かりを見る', screen.getByRole('heading', { name: '自動で見つけた手掛かり' })],
      ['調査条件を変える', screen.getByRole('heading', { name: '調査条件' })],
      ['出来事の一覧を見る', screen.getByRole('heading', { name: '出来事の一覧' })],
      ['影響範囲と変更を見る', screen.getByRole('heading', { name: '絞った対象の影響範囲と変更' })],
      ['保存と共有へ', screen.getByRole('heading', { name: '調査の保存と共有' })],
    ] as const) {
      let focusAtScroll: Element | null = null
      const scroll = vi.spyOn(pageScrollTarget(target), 'scrollIntoView').mockImplementation(() => {
        focusAtScroll = document.activeElement
      })
      expect(target).toHaveAttribute('tabindex', '-1')
      expect(scrollRules.find((rule) => target.matches(rule.selectorText))?.style.getPropertyValue('scroll-margin-top'))
        .toContain('var(--timeline-tabs-height) + var(--timeline-header-height)')
      fireEvent.click(within(navigation).getAllByRole('button', { name: button })[0])
      expect(scroll).toHaveBeenCalledWith({ block: 'start' })
      expect(focusAtScroll).toBe(target)
      expect(target).toHaveFocus()
    }
  })

  it('見出しが伸びると表示中の段の列だけをページ上で合わせ直す', async () => {
    const originalWidth = window.innerWidth
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly resize: () => void) {}
      observe(element: Element) { observers.set(element, this.resize) }
      disconnect() {}
    })
    try {
      setViewportWidth(1280)
      setup()
      renderTimeline()
      await answer(0, markerResponse())
      const header = investigationHeader()
      const height = vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, 170))
      const heading = screen.getByRole('heading', { name: '出来事の一覧', exact: true })
      const column = pageScrollTarget(heading)
      const position = vi.spyOn(column, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 218, 450, 360))
      const headingPosition = vi.spyOn(heading, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 222, 240, 24))
      act(() => observers.get(header)!())
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: /^3 出来事で確かめる/ }))

      const scrollPage = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
      const columnScroll = column.scrollTop
      height.mockReturnValue(new DOMRect(0, 44, 1280, 230))
      act(() => observers.get(header)!())
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, -57)
      expect(column.scrollTop).toBe(columnScroll)
      expect(heading).toHaveFocus()
      scrollPage.mockClear()

      fireEvent.click(overviewMarker(/^アラート 6 件/))
      const band = column.querySelector<HTMLElement>('.timeline-items__highlight[data-active]')!
      Object.defineProperties(column, {
        clientHeight: { value: 360 },
        scrollHeight: { value: 1000 },
      })
      // 一覧見出しは見えているが、列内の帯は画面の下に押し出されている。
      let columnTop = window.innerHeight - 130
      column.scrollTop = 80
      position.mockImplementation(() => new DOMRect(0, columnTop, 450, 360))
      vi.spyOn(heading.parentElement!, 'getBoundingClientRect').mockImplementation(() =>
        new DOMRect(0, columnTop + 100 - column.scrollTop, 450, 48),
      )
      headingPosition.mockImplementation(() => new DOMRect(0, columnTop + 104 - column.scrollTop, 240, 24))
      vi.spyOn(band, 'getBoundingClientRect').mockImplementation(() =>
        new DOMRect(0, columnTop + 260 - column.scrollTop, 450, 40),
      )
      const alignColumn = vi.spyOn(column, 'scrollIntoView').mockImplementation(() => {
        expect(column.scrollTop).toBe(100)
        columnTop = 305
      })
      scrollPage.mockClear()
      height.mockReturnValue(new DOMRect(0, 44, 1280, 260))
      act(() => observers.get(header)!())
      expect(alignColumn).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
      expect(column.scrollTop).toBe(100)
      expect(band.getBoundingClientRect().top).toBeGreaterThanOrEqual(header.getBoundingClientRect().bottom)
      expect(band.getBoundingClientRect().bottom).toBeLessThanOrEqual(window.innerHeight)
      expect(scrollPage).not.toHaveBeenCalled()
      alignColumn.mockClear()

      // ページを下に読み進め、列の見出しが見えなくなった状態。
      position.mockReturnValue(new DOMRect(0, 132, 450, 360))
      headingPosition.mockReturnValue(new DOMRect(0, 136, 240, 24))
      fireEvent.scroll(window)
      height.mockReturnValue(new DOMRect(0, 44, 1280, 270))
      act(() => observers.get(header)!())
      expect(scrollPage).not.toHaveBeenCalled()
      expect(alignColumn).not.toHaveBeenCalled()
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('段 3 で戻った行を読んでいるときに見出しが伸びたら、見出しの裏に入った列の分だけページを戻し、列の中は動かさない', async () => {
    const originalWidth = window.innerWidth
    const observers = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly resize: () => void) {}
      observe(element: Element) { observers.set(element, this.resize) }
      disconnect() {}
    })
    try {
      setViewportWidth(1280)
      setup()
      renderTimeline()
      await answer(0, markerResponse())
      const header = investigationHeader()
      const height = vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, 170))
      act(() => observers.get(header)!())
      fireEvent.click(overviewMarker(/^アラート 6 件/))
      const row = await rowButton(/CPU 高負荷: 再発/)
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: /^2 / }))
      const column = pageScrollTarget(screen.getByRole('heading', { name: '出来事の一覧', exact: true }))
      // 列の上端は見出しの下端（214）の 2px 下に接している。段の見出しは列の中で上へ送られて見えない。
      vi.spyOn(column, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 216, 450, 504))
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: /^3 / }))
      expect(row).toHaveFocus()
      column.scrollTop = 120
      const scrollPage = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
      height.mockReturnValue(new DOMRect(0, 44, 1280, 230))
      act(() => observers.get(header)!())
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, -60)
      expect(column.scrollTop).toBe(120)
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  describe('同じ条件の読み直しで列が動いたときのページの位置', () => {
    const originalWidth = window.innerWidth
    afterEach(() => setViewportWidth(originalWidth))

    /** 段 3 に移り、一覧の列の上端を固定の見出しの下端（214）の 2px 下に置く。 */
    const openItemsStep = async ({ width = 1280, active = true } = {}) => {
      vi.stubGlobal('ResizeObserver', class {
        observe() {}
        disconnect() {}
      })
      setViewportWidth(width)
      setup()
      const view = renderTimeline({ active })
      await answer(0)
      const header = investigationHeader()
      vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, 170))
      const column = pageScrollTarget(screen.getByRole('heading', { name: '出来事の一覧', exact: true }))
      const position = { top: 216 }
      vi.spyOn(column, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, position.top, 450, 360))
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: '3 出来事で確かめる' }))
      const scrollPage = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
      return { view, column, position, scrollPage }
    }
    /** 応答を反映するときに、列の上の欄が伸びて列が shift だけ動く。 */
    const respond = async (index: number, position: { top: number }, shift: number) => {
      await act(async () => {
        position.top += shift
        await answer(index)
      })
    }
    const refresh = () => fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新', exact: true }))
    /** 読み込みが失敗し、結果が消えて列の上の欄が縮み、列が shift だけ動く。 */
    const fail = async (index: number, position: { top: number }, shift: number) => {
      await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
      await act(async () => {
        position.top += shift
        harness.calls[index].resolve(jsonResponse({ detail: '一時的なエラー' }, 500))
      })
      await screen.findByRole('alert')
    }

    it('「更新」の応答で押し下げられた分だけページを戻し、列の中の位置は変えない', async () => {
      const { column, position, scrollPage } = await openItemsStep()
      column.scrollTop = 80
      refresh()
      await respond(1, position, 290)
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, 290)
      expect(column.scrollTop).toBe(80)
    })

    it('「更新」が失敗して結果が消え、列が見出しの裏へ引き上げられても、動いた分だけ戻す', async () => {
      const { position, scrollPage } = await openItemsStep()
      refresh()
      await fail(1, position, -246)
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, -246)
    })

    /**
     * openItemsStep と同じく段 3 に移り、固定の見出しの高さを変えられるようにする（ResizeObserver を手で呼ぶ）。
     * 見出しの下端は 214、列の上端は 216（2px 下に接している）。
     */
    const openItemsStepWithHeader = async () => {
      const observers = new Map<Element, () => void>()
      vi.stubGlobal('ResizeObserver', class {
        constructor(private readonly resize: () => void) {}
        observe(element: Element) { observers.set(element, this.resize) }
        disconnect() {}
      })
      setViewportWidth(1280)
      setup()
      renderTimeline()
      await answer(0)
      const header = investigationHeader()
      const height = vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, 170))
      act(() => observers.get(header)!())
      const column = pageScrollTarget(screen.getByRole('heading', { name: '出来事の一覧', exact: true }))
      const position = { top: 216 }
      vi.spyOn(column, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, position.top, 450, 360))
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: '3 出来事で確かめる' }))
      const scrollPage = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
      /** 読み込み中に見出しが 70px 縮み、列は 29px 下へ離れる（見出しの下端 144、列の上端 175）。続けて scroll の通知が来る。 */
      const shrinkHeaderThenScroll = () => {
        height.mockReturnValue(new DOMRect(0, 44, 1280, 100))
        position.top = 175
        act(() => observers.get(header)!())
        act(() => { window.dispatchEvent(new Event('scroll')) })
      }
      return { position, scrollPage, shrinkHeaderThenScroll }
    }

    it('読み直しを待つ間に見出しが縮んで列が離れても、結果で戻してから追跡を終える', async () => {
      const { position, scrollPage, shrinkHeaderThenScroll } = await openItemsStepWithHeader()
      refresh()
      shrinkHeaderThenScroll()
      expect(scrollPage).not.toHaveBeenCalled()
      // 結果が届き、列の上の欄が伸びて列が 290px 押し下げられる。接していたとき（差 2）まで戻す。
      await respond(1, position, 290)
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, 175 + 290 - 144 - 2)
    })

    it('再読み込みがまた失敗して結果が替わらなくても、読み込みの終わりで追跡を終える', async () => {
      const { position, scrollPage, shrinkHeaderThenScroll } = await openItemsStepWithHeader()
      refresh()
      await fail(1, position, 0)
      scrollPage.mockClear()
      fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
      shrinkHeaderThenScroll()
      await fail(2, position, 0)
      // 追跡を終えたので、列は見出しから 31px 離れた位置として覚え直している。次の結果では戻さない。
      refresh()
      await respond(3, position, 290)
      expect(scrollPage).not.toHaveBeenCalled()
    })

    it('条件を変えた読み込みが失敗して列が見出しの裏へ引き上げられたときは、その分だけ戻す', async () => {
      const { position, scrollPage } = await openItemsStep()
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await fail(1, position, -246)
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, -246)
    })

    it('列が動かなければページも動かさない', async () => {
      const { position, scrollPage } = await openItemsStep()
      refresh()
      await respond(1, position, 0)
      expect(scrollPage).not.toHaveBeenCalled()
    })

    it('利用者がページを動かして列が見出しから離れていたら戻さない', async () => {
      const { position, scrollPage } = await openItemsStep()
      position.top = 400
      fireEvent.scroll(window)
      refresh()
      await respond(1, position, 290)
      expect(scrollPage).not.toHaveBeenCalled()
    })

    it('条件を変えた応答では戻さない', async () => {
      const { position, scrollPage } = await openItemsStep()
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await respond(1, position, 290)
      expect(scrollPage).not.toHaveBeenCalled()
    })

    it('1 列の作業台では戻さない', async () => {
      const { column, position, scrollPage } = await openItemsStep({ width: 900 })
      // 1 列では一覧が列としてスクロールしないので、測る対象が無い。
      expect(column).not.toHaveClass('timeline-workbench__column')
      refresh()
      await respond(1, position, 290)
      expect(scrollPage).not.toHaveBeenCalled()
    })

    it('ほかのタブから戻ったときに列が見出しに接していれば、その位置を基に戻す', async () => {
      const { view, position, scrollPage } = await openItemsStep()
      const panel = (active: boolean) => (
        <ThemeProvider>
          <TimeZoneProvider>
            <TimelinePanel onError={onError} active={active} />
          </TimeZoneProvider>
        </ThemeProvider>
      )
      view.rerender(panel(false))
      position.top = 214
      view.rerender(panel(true))
      await respond(1, position, 0)
      refresh()
      await respond(2, position, 290)
      expect(scrollPage).toHaveBeenCalledExactlyOnceWith(0, 290)
    })

    it('ほかのタブから戻ったときは、離れる前ではなく戻ったときの位置を基にする', async () => {
      const { view, position, scrollPage } = await openItemsStep()
      const panel = (active: boolean) => (
        <ThemeProvider>
          <TimeZoneProvider>
            <TimelinePanel onError={onError} active={active} />
          </TimeZoneProvider>
        </ThemeProvider>
      )
      view.rerender(panel(false))
      // 隠れている間にほかのタブでページが動き、戻ったときには列が見出しから離れている。
      position.top = 400
      view.rerender(panel(true))
      // 戻ったときの読み直しに応え、そのあと「更新」する。
      await respond(1, position, 0)
      refresh()
      await respond(2, position, 290)
      expect(scrollPage).not.toHaveBeenCalled()
    })
  })

  it('読み直す間は表示中の条件を要約し、読み込みを見出しのライブ領域 1 つで知らせる', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    renderTimeline()
    const header = investigationHeader()
    const summary = within(header).getByRole('group', { name: '調査条件の要約' })
    const status = within(header).getByRole('status', { name: 'タイムラインの読み込み' })
    expect(status).toHaveTextContent('読み込み中…')
    expect(status).toHaveAttribute('aria-live', 'polite')
    // 次にすることの読み上げは別のライブ領域だが、読み込み中は何も読み上げない（状態の知らせと重ねない）。
    const nextLive = within(header).getByRole('group', { name: '次にすること' }).querySelector('[aria-live]')
    const notice = within(header).getByRole('status', { name: '条件変更の知らせ' })
    expect(Array.from(header.querySelectorAll('[aria-live], [role="status"]'))).toEqual([nextLive, status, notice])
    expect(notice).toBeEmptyDOMElement()
    expect(nextLive).toBeEmptyDOMElement()

    await answer(0)
    fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'ログ' }))
    fireEvent.change(screen.getByRole('combobox', { name: 'vCenter' }), { target: { value: '' } })
    // 下書きのあいだは読み込まず、要約は確定した条件のまま。
    expect(summary).toHaveTextContent('種別 すべて')
    expect(status).toHaveTextContent('件の出来事を表示しています')
    loadDraft()
    expect(summary).toHaveTextContent('固定期間:')
    expect(summary).toHaveTextContent('対象 vm-10')
    expect(summary).toHaveTextContent('種別 すべて')
    expect(status).toHaveTextContent('再集計中…（表示は前の結果のまま）')
    expect(Array.from(document.querySelectorAll('[role="status"]')).filter((element) =>
      element.textContent?.includes('再集計中…'))).toEqual([status])

    await answer(1)
    expect(summary).toHaveTextContent('直近 6 時間:')
    expect(summary).toHaveTextContent('vCenter すべて')
    expect(summary).toHaveTextContent('対象 指定なし')
    expect(summary).toHaveTextContent('種別 イベント・アラート・メトリクス')
    expect(status).toHaveTextContent('3 件の出来事を表示しています')
  })

  it('注記を畳んでいても、読み込みエラーを見出しの alert に出す', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({
      truncated: true,
      total_items: 500,
      omitted_sources: [{ source: 'log', reason: 'limit' }],
    }))
    const header = within(investigationHeader())
    const toggle = header.getByRole('button', { name: '詳しく' })
    const details = document.getElementById(toggle.getAttribute('aria-controls')!)!
    expect(details).not.toBeVisible()
    fireEvent.click(header.getByRole('button', { name: '更新' }))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    await act(async () => {
      harness.calls[1].resolve(jsonResponse({ detail: '読み込み失敗' }, 500))
    })
    const error = await header.findByRole('alert')
    expect(error).toBeVisible()
    expect(details).not.toContainElement(error)
    fireEvent.click(within(error).getByRole('button', { name: '再読み込み' }))
    await answer(2)
    expect(header.queryByRole('alert')).not.toBeInTheDocument()
  })

  it.each([false, true])('起点付きで開いた場合だけ 1023px 以下で一覧を先に配置する（起点あり: %s）', async (anchored) => {
    const anchor = anchored ? '2026-03-22T00:28:00Z' : null
    const anchorParam = anchor ? `&anchor=${anchor}` : ''
    window.history.replaceState(null, '', `/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z${anchorParam}`)
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1024)
      setup()
      renderTimeline()
      await answer(0, populated({ anchor_utc: anchor }))
      const items = screen.getByRole('region', { name: '出来事の一覧' })
      const overview = screen.getByRole('region', { name: '件数の推移' })
      const clues = screen.getByRole('region', { name: '自動で見つけた手掛かり' })
      const alarms = screen.getByText('選択期間のアラーム', { selector: 'summary strong' })
      const target = screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })
      expect(after(overview, clues)).toBe(true)
      expect(after(clues, alarms)).toBe(true)
      expect(after(alarms, target)).toBe(true)
      expect(after(target, items)).toBe(true)

      setViewportWidth(1023)
      expect(after(overview, clues)).toBe(true)
      expect(after(alarms, target)).toBe(true)
      expect(after(items, overview)).toBe(anchored)
      expect(after(target, items)).toBe(!anchored)
      if (anchored) {
        fireEvent.click(within(investigationSteps()).getByRole('button', { name: '起点付近へ移動' }))
        const nearest = await rowButton(/CPU 高負荷: 発火/)
        expect(nearest).toHaveFocus()
        expect(nearest).toHaveAttribute('aria-expanded', 'true')
      }
      setViewportWidth(1024)
      expect(after(target, items)).toBe(true)
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('対象の入口は狭い幅で影響範囲を先に示し、幅やフォーカスの変化で強調を消さない', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1024)
      setup()
      renderTimeline()
      const target = screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })
      expect(target).not.toHaveAttribute('data-entry-emphasis')
      await answer(0)
      const overview = screen.getByRole('region', { name: '件数の推移' })
      expect(after(overview, target)).toBe(true)
      expect(target).toHaveAttribute('data-entry-emphasis', 'true')
      const outline = timelineStyles().find((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule &&
        rule.selectorText.includes('data-entry-emphasis') && target.matches(rule.selectorText))
      expect(outline?.style.outline).toContain('var(--color-accent-text)')
      const heading = within(target).getByRole('heading', { name: '絞った対象の影響範囲と変更' })
      heading.focus()
      setViewportWidth(1023)
      expect(after(target, overview)).toBe(true)
      setViewportWidth(768)
      expect(after(target, overview)).toBe(true)
      expect(heading).toHaveFocus()
      expect(target).toHaveAttribute('data-entry-emphasis', 'true')
      expect(harness.calls).toHaveLength(1)

      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
      expect(target).not.toHaveAttribute('data-entry-emphasis')
      await answer(1)
      expect(target).not.toHaveAttribute('data-entry-emphasis')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('起点付きの入口は今の応答の最近傍行を一度強調し、読み込み中に操作した入口では出さない', async () => {
    const anchor = '2026-03-22T00:30:00Z'
    window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${anchor}`)
    setup()
    renderTimeline()
    await answer(0, populated({ anchor_utc: anchor }))
    const row = (await rowButton(/起点に最も近い/)).closest('li')!
    const target = screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })
    expect(target).not.toHaveAttribute('data-entry-emphasis')
    expect(row).toHaveAttribute('data-entry-emphasis', 'true')
    const nearestOutline = timelineStyles().find((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule &&
      rule.selectorText === '.timeline-row--nearest')
    expect(nearestOutline?.style.boxShadow).toBe('0 0 0 2px var(--color-primary)')
    const entryOutline = timelineStyles().find((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule &&
      rule.selectorText.includes('.timeline-row--nearest[data-entry-emphasis') && row.matches(rule.selectorText))
    expect(entryOutline?.style.outlineOffset).toBe('-9px')
    fireEvent.change(screen.getByLabelText('並び順'), { target: { value: 'asc' } })
    expect(row).not.toHaveAttribute('data-entry-emphasis')
    expect(row).toHaveClass('timeline-row--nearest')
    expect(row).toHaveTextContent('起点に最も近い')

    const nextAnchor = '2026-03-22T00:12:00Z'
    act(() => {
      window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${nextAnchor}`)
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(row).not.toHaveAttribute('data-entry-emphasis')
    fireEvent.click(within(investigationHeader()).getByRole('button', { name: '調査条件を変える' }))
    await answer(1, populated({ anchor_utc: nextAnchor }))
    const nextRow = (await rowButton(/起点に最も近い/)).closest('li')!
    expect(nextRow).not.toHaveAttribute('data-entry-emphasis')

    act(() => {
      window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${anchor}`)
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    await answer(2, populated({ anchor_utc: anchor }))
    const reopenedRow = (await rowButton(/起点に最も近い/)).closest('li')!
    expect(reopenedRow).toHaveAttribute('data-entry-emphasis', 'true')
    const chart = screen.getByRole('application', { name: '件数の推移グラフ' })
    fireEvent.keyDown(chart, { key: 'End' })
    expect(reopenedRow).not.toHaveAttribute('data-entry-emphasis')
  })

  it.each(['段の名前', '移動先'])('見出しで案内と注記を読む間は入口の枠を保ち、メニューの%sを選ぶと外す', async (selection) => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(390)
      window.history.replaceState(null, '', FIXED_IMPACT_HASH)
      setup()
      renderTimeline()
      await answer(0, populated({ truncated: true, total_items: 500, omitted_sources: [{ source: 'log', reason: 'limit' }] }))
      const target = screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })
      const header = within(investigationHeader())
      const guide = within(header.getByRole('group', { name: '次にすること' })).getByRole('button', { name: '次にすること' })
      const summary = header.getByLabelText(/^調査の手順 3 出来事で確かめる/, { selector: 'summary' })
      const menu = summary.closest('details')!
      expect(target).toHaveAttribute('data-entry-emphasis', 'true')
      for (const disclosure of [guide, resultNotesToggle()]) {
        fireEvent.click(disclosure)
        expect(disclosure).toHaveAttribute('aria-expanded', 'true')
        expect(target).toHaveAttribute('data-entry-emphasis', 'true')
        fireEvent.click(disclosure)
        expect(disclosure).toHaveAttribute('aria-expanded', 'false')
        expect(target).toHaveAttribute('data-entry-emphasis', 'true')
      }
      fireEvent.click(summary)
      menu.open = true
      fireEvent(menu, new Event('toggle'))
      expect(target).toHaveAttribute('data-entry-emphasis', 'true')
      const name = selection === '段の名前' ? /^2 手掛かりを見つける/ : '件数の推移を見る'
      fireEvent.click(within(menu).getByRole('button', { name }))
      expect(menu.open).toBe(false)
      expect(target).not.toHaveAttribute('data-entry-emphasis')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it.each([
    ['ArrowRight', '検知と変更', '初出と平常比較'],
    ['ArrowLeft', '検知と変更', '初出と平常比較'],
    ['End', '検知と変更', '初出と平常比較'],
    ['Home', '初出と平常比較', '検知と変更'],
  ])('手掛かりのタブを %s で切り替えると入口の枠を外す', async (key, from, to) => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    renderTimeline()
    await answer(0)
    const target = screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
    const source = screen.getByRole('tab', { name: new RegExp(`^${from}`) })
    source.focus()
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
    fireEvent.keyDown(source, { key })
    const selected = screen.getByRole('tab', { name: new RegExp(`^${to}`) })
    expect(selected).toHaveFocus()
    expect(selected).toHaveAttribute('aria-selected', 'true')
    expect(target).not.toHaveAttribute('data-entry-emphasis')
  })

  it.each([
    ['固定期間', FIXED_IMPACT_HASH],
    ['直近 N 時間', `/#/timeline?range=1h&vcenter_id=${VC}&entity_moid=vm-10`],
  ])('%s の入口の枠はタブを隠して戻るときや直近 N 時間を読み直す間も残る', async (period, hash) => {
    window.history.replaceState(null, '', hash)
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-03-22T01:00:00Z'))
    setup()
    const panel = (active: boolean) => (
      <div hidden={!active}><ThemeProvider><TimeZoneProvider>
        <TimelinePanel onError={onError} active={active} />
      </TimeZoneProvider></ThemeProvider></div>
    )
    const { rerender } = render(panel(true))
    await answer(0)
    const target = screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
    window.history.replaceState(null, '', '/#/settings/vcenters')
    rerender(panel(false))
    expect(target).not.toBeVisible()
    now.mockReturnValue(Date.parse('2026-03-22T01:05:00Z'))
    window.history.replaceState(null, '', '/#/timeline')
    rerender(panel(true))
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
    if (period === '固定期間') {
      expect(harness.calls).toHaveLength(1)
      return
    }
    await answer(1)
    expect(harness.calls[1].body.from).toBe('2026-03-22T00:05:00.000Z')
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
    now.mockReturnValue(Date.parse('2026-03-22T01:10:00Z'))
    fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
    await answer(2)
    expect(harness.calls[2].body.from).toBe('2026-03-22T00:10:00.000Z')
    expect(target).toHaveAttribute('data-entry-emphasis', 'true')
  })

  it('2 列で一覧へ移動すると、並び順を含む見出しの行全体が列の上に来る', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1280)
      setup()
      renderTimeline()
      await answer(0)
      const column = screen.getByRole('region', { name: '出来事の一覧' })
      const heading = within(column).getByRole('heading', { name: '出来事の一覧' })
      Object.defineProperties(column, {
        clientHeight: { value: 600 },
        scrollHeight: { value: 1800 },
      })
      column.scrollTop = 200
      vi.spyOn(column, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 100, 450, 600))
      vi.spyOn(heading.parentElement!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, -96, 450, 64))
      vi.spyOn(heading, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, -76, 220, 24))

      fireEvent.click(screen.getByRole('button', { name: '出来事の一覧を見る' }))
      expect(heading).toHaveFocus()
      expect(column.scrollTop).toBe(4)
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('件数の推移は全幅で、作業台は 1023px 以下で 1 列になる', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1024)
      setup()
      renderTimeline()
      await answer(0)
      const overview = screen.getByRole('region', { name: '件数の推移' }).parentElement!
      const results = overview.parentElement!
      expect(timelineStyles().some((rule) => rule instanceof CSSStyleRule &&
        overview.matches(rule.selectorText) && rule.style.getPropertyValue('grid-column') === '1 / -1')).toBe(true)
      expect(results).not.toHaveAttribute('data-narrow')
      setViewportWidth(1023)
      expect(results).toHaveAttribute('data-narrow')
      setViewportWidth(1024)
      expect(results).not.toHaveAttribute('data-narrow')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('1024px から左右の列をスクロール領域にして、選択期間のアラームをカードにする', async () => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1024)
      setupAlarmClues()
      const view = render(
        <div className="app">
          <div className="tabs" data-testid="tabs" />
          <ThemeProvider>
            <TimeZoneProvider>
              <TimelinePanel onError={onError} />
            </TimeZoneProvider>
          </ThemeProvider>
        </div>,
      )
      await answer(0)
      const details = screen.getByText('選択期間のアラーム', { selector: 'summary strong' }).closest('details')!
      act(() => { details.open = true })
      const alarms = within(details)
      await alarms.findByRole('list', { name: '' })
      expect(alarms.queryByRole('table')).not.toBeInTheDocument()

      const left = screen.getByRole('region', { name: '手掛かりと影響' })
      expect(left).toContainElement(details)
      const right = screen.getByRole('region', { name: '出来事の一覧' })
      const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
      const picker = within(left).getByRole('combobox', { name: '手掛かりを探すアラーム' })
      expect(rules.some((rule) => picker.parentElement?.matches(rule.selectorText) &&
        rule.style.getPropertyValue('grid-template-columns').includes('minmax(0'))).toBe(true)
      expect(rules.some((rule) => picker.matches(rule.selectorText) &&
        rule.style.getPropertyValue('max-width') === '100%' &&
        Number.parseFloat(rule.style.getPropertyValue('min-width')) === 0)).toBe(true)
      for (const column of [left, right]) {
        expect(column).toHaveClass('timeline-workbench__column')
        const scrollRule = rules.find((rule) => column.matches(rule.selectorText) && rule.style.overflow === 'auto')
        expect(scrollRule?.style.height).toContain('--timeline-workbench-height')
        const height = scrollRule?.style.getPropertyValue('--timeline-workbench-height')
        expect(height).toContain('100vh')
        expect(height).toContain('--timeline-tabs-height')
        expect(height).toContain('--timeline-header-height')
        expect(height).toMatch(/^max\(calc\(.*\), 360px\)$/)
        const margin = scrollRule?.style.getPropertyValue('--timeline-target-scroll-margin')
        expect(margin).toContain('--timeline-highlight-height')
        expect(margin).not.toMatch(/--timeline-(tabs|header)-height/)
      }
      const banner = right.querySelector('.timeline-items__highlight')!
      banner.setAttribute('data-active', 'true')
      const bannerRules = () => rules.filter((rule) => banner.matches(rule.selectorText))
      const topOffsets = () => bannerRules().map((rule) => rule.style.top).filter(Boolean)
      expect(bannerRules().some((rule) => rule.style.position === 'sticky')).toBe(true)
      const stickyCover = bannerRules().find((rule) => rule.style.getPropertyValue('box-shadow').includes('--color-background-elevated'))
      expect(stickyCover?.style.cssText ?? '').toMatch(/border-radius:\s*0(?:px)?;/)
      expect(topOffsets().at(-1)).toBe('0px')
      const row = await rowButton(/CPU 高負荷: 発火/)
      expect(rules.some((rule) => row.matches(rule.selectorText) &&
        rule.style.getPropertyValue('scroll-margin-top').includes('--timeline-target-scroll-margin'))).toBe(true)

      const navigation = screen.getByRole('region', { name: '調査の見出し' })
      Object.defineProperty(navigation, 'offsetHeight', { value: 72 })
      Object.defineProperty(screen.getByTestId('tabs'), 'offsetHeight', { value: 52 })
      const page = document.documentElement
      const pageInset = () => page.style.getPropertyValue('--timeline-page-scroll-padding')
      setViewportWidth(1023)
      expect(left).not.toHaveClass('timeline-workbench__column')
      expect(right).not.toHaveClass('timeline-workbench__column')
      expect(details).toHaveAttribute('open')
      expect(alarms.getByRole('table')).toBeInTheDocument()
      expect(alarms.queryByRole('list')).not.toBeInTheDocument()
      expect(topOffsets().at(-1)).toContain('--timeline-bars-height')
      expect(pageInset()).toBe('')

      setViewportWidth(1024)
      expect(alarms.getByRole('list')).toBeInTheDocument()
      expect(pageInset()).toBe('124px')
      expect(rules.find((rule) => page.matches(rule.selectorText) && rule.style.getPropertyValue('scroll-padding-top'))
        ?.style.getPropertyValue('scroll-padding-top')).toContain('--timeline-page-scroll-padding')
      setViewportWidth(1023)
      expect(pageInset()).toBe('')
      setViewportWidth(1024)
      view.unmount()
      expect(pageInset()).toBe('')
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('前の結果がある再集計では件数の推移と作業台を破線で囲み、列に案内を残す', async () => {
    setup()
    renderTimeline()
    const status = screen.getByRole('status', { name: 'タイムラインの読み込み' })
    expect(status).toHaveTextContent('読み込み中…')
    await answer(0)
    const workbench = screen.getByRole('region', { name: '出来事の一覧' }).parentElement!
    const row = await rowButton(/CPU 高負荷: 発火/)
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await waitFor(() => expect(status).toHaveTextContent('再集計中…'))
    expect(workbench).toHaveAttribute('aria-busy', 'true')
    expect(row).toBeInTheDocument()
    const rules = timelineStyles().filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    const left = screen.getByRole('region', { name: '手掛かりと影響' })
    const right = screen.getByRole('region', { name: '出来事の一覧' })
    const overview = screen.getByRole('region', { name: '件数の推移' }).parentElement!
    const noticeText = '再集計中…（表示は前の結果のまま）'
    expect(status).toHaveTextContent(noticeText)
    for (const column of [left, right]) {
      const notice = within(column).getByText(noticeText)
      expect(notice).toBeVisible()
      expect(notice).toHaveAttribute('aria-hidden', 'true')
      const sticky = notice.closest('[data-workbench-sticky]')
      expect(rules.some((rule) => sticky?.matches(rule.selectorText) && rule.style.position === 'sticky')).toBe(true)
      // 横並びの強調帯では 1 行分を取る。縦並びの左列では通知が列全体の高さを取らない。
      expect(rules.some((rule) => notice.matches(rule.selectorText) && rule.style.getPropertyValue('flex-basis') === '100%'))
        .toBe(column === right)
    }
    expect(rules.some((rule) => left.matches(rule.selectorText) && rule.style.display === 'flex' && rule.style.flexDirection === 'column')).toBe(true)
    for (const column of [left, right, overview]) {
      const outline = rules.find((rule) => column.matches(rule.selectorText) && rule.style.getPropertyValue('outline-style') === 'dashed')
      expect(outline?.style.getPropertyValue('outline-color')).toContain('--color-text-secondary')
      expect(rules.filter((rule) => column.matches(rule.selectorText) || workbench.matches(rule.selectorText))
        .every((rule) => !rule.style.opacity || Number(rule.style.opacity) === 1)).toBe(true)
    }
    await answer(1)
    expect(workbench).toHaveAttribute('aria-busy', 'false')
    expect(workbench).not.toHaveClass('timeline-results--loading')
    expect(status).not.toHaveTextContent('再集計中…')
    expect(screen.queryByText(noticeText)).not.toBeInTheDocument()
  })

  it('結果を失った後に再読み込みすると最初の読み込みと同じ表示に戻る', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const status = screen.getByRole('status', { name: 'タイムラインの読み込み' })
    const workbench = screen.getByRole('region', { name: '出来事の一覧' }).parentElement!
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    await act(async () => harness.calls[1].resolve(jsonResponse({ detail: '一時的なエラー' }, 500)))
    expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    await waitFor(() => expect(workbench).toHaveAttribute('aria-busy', 'true'))
    expect(status).toHaveTextContent(/^読み込み中…$/)
    expect(workbench).not.toHaveClass('timeline-results--loading')
    expect(screen.queryByText(/表示は前の結果のまま/)).not.toBeInTheDocument()
    await answer(2)
  })

  it('不正な期間で結果が消えたあと、正しい期間の読み込みで前の結果があると表示しない', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const status = screen.getByRole('status', { name: 'タイムラインの読み込み' })
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T01:00:00Z&to=2026-03-22T00:00:00Z')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await screen.findByRole('alert')
    expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()
    window.history.replaceState(null, '', '/#/timeline?range=1h')
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(status).toHaveTextContent(/^読み込み中…$/))
    expect(screen.queryByText(/表示は前の結果のまま/)).not.toBeInTheDocument()
    await answer(1)
  })

  it.each([false, true])('幅をまたいだ並べ替えでフォーカスが落ちたときだけ復帰する（別の操作をフォーカス: %s）', async (moveFocus) => {
    const originalWidth = window.innerWidth
    try {
      setViewportWidth(1023)
      window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&anchor=2026-03-22T00:30:00Z')
      setup()
      renderTimeline()
      await answer(0, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))
      const list = screen.getByRole('region', { name: '出来事の一覧' })
      const control = within(list).getByRole('combobox', { name: '並び順' })
      const update = screen.getByRole('button', { name: '更新' })
      const workbench = list.parentElement!
      const append = workbench.appendChild.bind(workbench)
      // happy-dom は DOM の移動で自動的に blur しないため、ブラウザで起こるフォーカスの脱落を再現する。
      const loseFocus = vi.fn(() => moveFocus ? update.focus() : control.blur())
      vi.spyOn(workbench, 'appendChild').mockImplementation(<T extends Node>(child: T): T => {
        if (child === list) loseFocus()
        return append(child)
      })
      act(() => control.focus())
      const focus = control.focus.bind(control)
      // React の自動復帰が効かない場合も、操作の位置を変えずに復帰できることを確かめる。
      vi.spyOn(control, 'focus').mockImplementation((options) => {
        if (options?.preventScroll) focus(options)
      })
      setViewportWidth(1024)
      expect(loseFocus).toHaveBeenCalledOnce()
      expect(moveFocus ? update : control).toHaveFocus()
    } finally {
      setViewportWidth(originalWidth)
    }
  })

  it('検知が無いと「検知した障害パターン」の欄を出さない', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({
      highlights: { ...populated().highlights, detected_patterns: [], detected_patterns_total: 0, omitted_patterns: [] },
    }))
    const highlights = await screen.findByRole('region', { name: '期間全体の手掛かり' })
    expect(within(highlights).queryByRole('heading', { name: '検知した障害パターン' })).not.toBeInTheDocument()
  })

  it('自動で見つけた手掛かりの要約で 0 件と判定や表示の省略を区別する', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: { ...populated().highlights, new_log_patterns: [] } }))
    const clues = await screen.findByRole('region', { name: '自動で見つけた手掛かり' })
    const summary = within(clues).getByText(/障害パターン 0 件/, { selector: 'p' }).parentElement!
    expect(within(clues).getByRole('heading', { name: '影響の大きい対象' })).toBeVisible()
    expect(summary).toHaveTextContent('最初の兆候')
    expect(summary).toHaveTextContent('影響の大きい対象 vm-a（3 件）')
    expect(summary).toHaveTextContent('障害パターン 0 件')
    expect(summary).toHaveTextContent('初出ログ 0 種類')
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, populated({
      highlights: { ...populated().highlights, omitted_patterns: ['sample-pattern'], new_log_patterns: null },
      omitted_sources: [{ source: 'log', reason: 'row_limit' }],
    }))
    expect(summary).not.toHaveTextContent('障害パターン 0 件')
    expect(summary).toHaveTextContent('障害パターン 1 種類の判定を省略')
    expect(summary).toHaveTextContent('初出ログは未判定')
    expect(summary).toHaveTextContent('一覧のログを省略')
  })

  it('対象未確定のカードでは vCenter と moid の分かる最初の候補で絞り、同じカードの見出しへフォーカスする', async () => {
    setup()
    renderTimeline()
    const response = populated()
    const [candidate] = response.highlights.top_entities
    await answer(0, populated({ highlights: {
      ...response.highlights,
      top_entities: [
        { ...candidate, entity_name: '名前のみ', entity_moid: null },
        { ...candidate, entity_name: 'vCenter 不明', vcenter_id: null },
        candidate,
        { ...candidate, entity_name: 'vm-b', entity_moid: 'vm-11' },
      ],
    } }))
    const target = within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
    expect(target.getByText(/vCenter と対象（ホスト・VM）を 1 つに決めると/)).toBeVisible()
    const button = target.getByRole('button', { name: 'vm-a（vc-main）で絞る' })
    act(() => button.focus())
    fireEvent.click(button)
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC, entity_moid: 'vm-10' })
    expect(button).not.toBeInTheDocument()
    expect(target.getByRole('heading', { name: '絞った対象の影響範囲と変更' })).toHaveFocus()
  })

  it('名前だけの候補しかなければ、影響範囲のカードから調査条件へ戻れる', async () => {
    setup()
    renderTimeline()
    const response = populated()
    await answer(0, { ...response, highlights: { ...response.highlights, top_entities: [
      { ...response.highlights.top_entities[0], entity_moid: null },
    ] } })
    const target = within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
    expect(target.getByText(/影響の大きい対象の候補がありません/)).toBeVisible()
    expect(target.queryByRole('button', { name: /で絞る$/ })).not.toBeInTheDocument()
    fireEvent.click(target.getByRole('button', { name: '調査条件へ移動' }))
    expect(screen.getByRole('heading', { name: '調査条件' })).toHaveFocus()
  })

  it('対象未確定のカードでは、初回の読み込み中や失敗を候補なしと案内しない', async () => {
    setup()
    renderTimeline()
    const card = within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
    expect(card.getByText('読み込み中…')).toBeVisible()
    expect(card.queryByText(/影響の大きい対象の候補がありません/)).not.toBeInTheDocument()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => harness.calls[0].resolve(jsonResponse({}, 500)))
    expect(card.getByText(/読み込みに失敗したため表示できません/)).toBeVisible()
    expect(card.queryByText(/影響の大きい対象の候補がありません/)).not.toBeInTheDocument()
  })

  it('対象が確定していて期間が無効なら、影響範囲のカードに条件を見直す案内を出す', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH.replace('2026-03-22T01:00:00Z', '2026-09-22T01:00:00Z'))
    setup()
    renderTimeline()
    const message = (await screen.findByRole('alert')).querySelector('p')!.textContent!
    const target = within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
    expect(target.getByText(`${message} 調査条件を見直してください。`)).toBeVisible()
    expect(target.queryByText(/vCenter と対象（ホスト・VM）を 1 つに決めると/)).not.toBeInTheDocument()
  })

  it('一意の対象では構成変更と構成の差分を同じ移動先に表示する', async () => {
    window.history.replaceState(null, '', FIXED_IMPACT_HASH)
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      config_changes: [{ ...CONFIG_CHANGE, entity_moid: 'vm-10' }],
      config_changes_total: 1,
    } }))
    const target = within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
    expect(target.getByRole('region', { name: '構成変更' })).toHaveTextContent('VM の構成変更')
    expect(target.getByRole('region', { name: '構成の差分' })).toBeInTheDocument()
    const clues = within(screen.getByRole('region', { name: '自動で見つけた手掛かり' }))
    expect(clues.getByText(/構成変更 1 件/)).toBeVisible()
    const highlights = within(screen.getByRole('region', { name: '期間全体の手掛かり' }))
    expect(highlights.queryByRole('region', { name: '構成変更' })).toBeNull()
    fireEvent.click(highlights.getByRole('button', { name: '対象の構成変更を見る' }))
    expect(target.getByRole('heading', { name: '絞った対象の影響範囲と変更' })).toHaveFocus()
    // 対象を絞る入口では、次にすることにも同じ名前のボタンが出るので、段の移動ボタンを押す。
    fireEvent.click(within(investigationSteps()).getByRole('button', { name: '影響範囲と変更を見る' }))
    expect(target.getByRole('heading', { name: '絞った対象の影響範囲と変更' })).toHaveFocus()
  })

  it('検知を最初の兆候と影響の大きい対象と同じタブに出し、照合に不要な定義は取得しない', async () => {
    setup()
    const loadDefinitions = vi.fn(() => jsonResponse([]))
    harness.extra.set('/api/event-patterns', loadDefinitions)
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights, detected_patterns: [DETECTED_PATTERN], detected_patterns_total: 1, omitted_patterns: [],
    } }))
    const highlights = within(await screen.findByRole('region', { name: '期間全体の手掛かり' }))
    for (const name of ['最初の兆候', '影響の大きい対象', '検知した障害パターン']) {
      expect(highlights.getByRole('heading', { name })).toBeInTheDocument()
    }
    expect(loadDefinitions).not.toHaveBeenCalled()
  })

  it.each([
    { level: 'critical', levelLabel: 'クリティカル', entity_name: 'esx-pattern', entityLabel: 'esx-pattern' },
    { level: 'error', levelLabel: 'エラー', entity_name: null, entityLabel: 'host-10' },
    { level: 'warning', levelLabel: '警告', entity_name: 'esx-pattern', entityLabel: 'esx-pattern' },
  ] as const)('検知の情報と折りたたんだ説明を出す（$level、$entityLabel）', async ({ level, levelLabel, entity_name, entityLabel }) => {
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      detected_patterns: [{ ...DETECTED_PATTERN, level, entity_name }], detected_patterns_total: 1,
    } }))
    const patterns = await screen.findByRole('region', { name: '検知した障害パターン' })
    expect(patterns).toBeVisible()
    const card = within(patterns)
    expect(card.getByText(DETECTED_PATTERN.title)).toBeInTheDocument()
    expect(card.getByText(levelLabel)).toBeInTheDocument()
    expect(card.getByText(entityLabel)).toBeInTheDocument()
    expect(card.getByText('vc-pattern')).toBeInTheDocument()
    expect(card.getByText(/8:55:00.*～.*9:15:00/)).toBeInTheDocument()
    expect(card.getByText('3 件')).toBeInTheDocument()
    expect(card.queryByRole('button', { name: 'この対象で絞る' })).not.toBeInTheDocument()
    const summary = card.getByText('説明')
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    expect(within(details).getByText(DETECTED_PATTERN.description)).toBeVisible()
  })

  it('同じホストの PDL をデバイス ID と特定できない表示で区別できる', async () => {
    setup()
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
    renderTimeline()
    const pdl = { ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL',
      subject: 'device', event_count: 1, last_utc: DETECTED_PATTERN.first_utc } as const
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      detected_patterns: [
        { ...pdl, device_id: 'naa.a01', event_ids: [20] },
        { ...pdl, device_id: 'naa.b02', event_ids: [21] },
        { ...pdl, device_id: null, event_ids: [22] },
        { ...pdl, device_id: null, event_ids: [23] },
        DETECTED_PATTERN,
      ],
      detected_patterns_total: 5,
    } }))
    const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
    const time = formatIsoInTimeZone(pdl.first_utc, 'UTC')
    for (const text of ['デバイス naa.a01', 'デバイス naa.b02',
      'デバイスを特定できません（イベント ID 22）', 'デバイスを特定できません（イベント ID 23）']) {
      expect(patterns.getByText(text)).toBeVisible()
      expect(patterns.getByRole('button', {
        name: 'ここを起点にする', description: `PDL esx-pattern ${text} ${time}`,
      })).toBeInTheDocument()
      expect(patterns.getByRole('button', {
        name: 'インシデントに追加', description: `PDL esx-pattern ${text} ${time}`,
      })).toBeInTheDocument()
    }
    expect(patterns.getByRole('button', {
      name: 'ここを起点にする', description: `${DETECTED_PATTERN.title} esx-pattern`,
    })).toBeInTheDocument()
  })

  it('デバイスを特定できた PDL のカードにだけ、データストアと VM の照会を出す（Issue #562 の PR F1b）', async () => {
    setup()
    renderTimeline()
    const pdl = { ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL',
      subject: 'device', event_count: 1, last_utc: DETECTED_PATTERN.first_utc } as const
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      detected_patterns: [
        { ...pdl, device_id: 'naa.a01', event_ids: [20] },
        { ...pdl, device_id: null, event_ids: [22] },
        DETECTED_PATTERN,
      ],
      detected_patterns_total: 3,
    } }))
    const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
    const lookups = patterns.getAllByText('このデバイスのデータストアと VM', { selector: 'summary' })
    expect(lookups).toHaveLength(1)
    expect(lookups[0].closest('li')).toHaveTextContent('デバイス naa.a01')
  })

  it('検知から「ここを起点にする」と、検知の最初の時刻で再集計する', async () => {
    setup()
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights, detected_patterns: [DETECTED_PATTERN], detected_patterns_total: 1,
    } }))
    const patterns = await screen.findByRole('region', { name: '検知した障害パターン' })
    fireEvent.click(within(patterns).getByRole('button', { name: 'ここを起点にする' }))
    await answer(1)
    // API の anchor_time は JSON では anchor という名前で送る。
    expect(harness.calls[1].body.anchor).toBe('2026-03-21T23:55:00.000Z')
    expect(harness.calls[1].body).toMatchObject({ from: harness.calls[0].body.from, to: harness.calls[0].body.to })
  })

  it('起点ボタンをパターン名と対象で区別できる', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      detected_patterns: [DETECTED_PATTERN, { ...DETECTED_PATTERN, entity_moid: 'host-20', entity_name: null }],
      detected_patterns_total: 2,
    } }))
    const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
    for (const target of ['esx-pattern', 'host-20']) {
      expect(patterns.getByRole('button', {
        name: 'ここを起点にする', description: `${DETECTED_PATTERN.title} ${target}`,
      })).toBeInTheDocument()
    }
  })

  it('最初と最後が同じ時刻なら 1 回だけ表示する', async () => {
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    setup()
    renderTimeline()
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      detected_patterns: [{ ...DETECTED_PATTERN, last_utc: '2026-03-21T23:55:00Z' }],
      detected_patterns_total: 1,
    } }))
    const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
    expect(patterns.getByText(/8:55:00/)).not.toHaveTextContent('～')
  })

  it('表示上限を超えた件数と、判定しなかったパターンを知らせる', async () => {
    setup()
    renderTimeline()
    const displayed = Array.from({ length: 20 }, (_, i) => ({ ...DETECTED_PATTERN, entity_moid: `host-${i}` }))
    await answer(0, populated({ highlights: {
      ...populated().highlights,
      detected_patterns: displayed, detected_patterns_total: 23, omitted_patterns: ['apd-timeout'],
    } }))
    const patterns = await screen.findByRole('region', { name: '検知した障害パターン' })
    expect(within(patterns).getByText('ほかに 3 件')).toBeInTheDocument()
    expect(screen.getByText(/件数が多すぎるため判定しなかったパターンがあります/)).toHaveTextContent('apd-timeout')
  })

  describe('検知のまとまり（Issue #573）', () => {
    const PDL_MEMBER = {
      ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL', level: 'critical', subject: 'device', device_id: 'naa.600a',
      first_utc: '2026-03-22T00:05:00Z', last_utc: '2026-03-22T00:05:00Z', event_count: 1,
    } as const
    const members = [
      { ...PDL_MEMBER, entity_moid: 'host-1', entity_name: 'esx-a', event_ids: [31] },
      { ...PDL_MEMBER, entity_moid: 'host-2', entity_name: 'esx-b', event_ids: [32], first_utc: '2026-03-22T00:06:00Z', last_utc: '2026-03-22T00:06:00Z' },
      { ...PDL_MEMBER, entity_moid: 'host-3', entity_name: 'esx-c', event_ids: [33, 34], event_count: 2 },
    ]
    const group = (overrides: Record<string, unknown> = {}) => ({
      kind: 'group',
      group: {
        group_id: '0123456789abcdef', pattern_id: 'pdl', title: 'PDL', description: 'PDL の説明', level: 'critical',
        vcenter_id: VC, vcenter_name: 'vc-pattern', scope: { kind: 'device', moid: null, name: null, device_id: 'naa.600a' },
        host_count: 3, first_utc: '2026-03-22T00:05:00Z', last_utc: '2026-03-22T00:06:00Z', event_count: 4,
        members, members_total: 3, ...overrides,
      },
    })
    const grouped = (rows: unknown[], rowsTotal: number) => populated({ highlights: {
      ...populated().highlights,
      detected_patterns: [...members, DETECTED_PATTERN], detected_patterns_total: 4,
      detected_pattern_rows: rows, detected_pattern_rows_total: rowsTotal,
    } })

    it('まとまりを 1 枚のカードにし、デバイスとホストの台数を出して、ホストごとの検知をたどれる', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      setup()
      renderTimeline()
      await answer(0, grouped([group(), { kind: 'detection', detection: DETECTED_PATTERN }], 5))
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      const card = within(patterns.getByRole('group', { name: /^PDL デバイス naa\.600a のホスト 3 台 / }))
      expect(card.getByText('デバイス naa.600a のホスト 3 台')).toBeVisible()
      expect(card.getByText('4 件')).toBeVisible()
      expect(card.getByText(`${formatIsoInTimeZone('2026-03-22T00:05:00Z', 'UTC')} ～ ${formatIsoInTimeZone('2026-03-22T00:06:00Z', 'UTC')}`)).toBeVisible()
      // まとまりは 1 行と数える（今の検知の 4 件ではなく、行の合計 5 件のうち 2 行を表示）。
      expect(patterns.getByText('ほかに 3 件')).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: /検知と変更（障害 5・/ })).toBeInTheDocument()
      // 見出しの「ここを起点にする」は、まとまりの最初の時刻。メンバーのボタンと説明（期間を含む）で見分けられる。
      const period = `${formatIsoInTimeZone('2026-03-22T00:05:00Z', 'UTC')} ～ ${formatIsoInTimeZone('2026-03-22T00:06:00Z', 'UTC')}`
      const anchor = card.getByRole('button', { name: 'ここを起点にする', description: `PDL デバイス naa.600a のホスト 3 台 ${period}` })
      // 見出しの操作は「ここを起点にする」と「インシデントに追加」だけ。一覧の強調は「ホストごとの検知」の中に置き、関連の行の操作は出さない。
      const header = card.getByRole('button', { name: 'ここを起点にする', description: /ホスト 3 台/ }).parentElement!
      expect(within(header).getAllByRole('button').map((button) => button.textContent)).toEqual(['ここを起点にする', 'インシデントに追加'])
      expect(card.queryByRole('button', { name: /^ほかに同じ対象・同じ時間帯の行/ })).not.toBeInTheDocument()
      const hosts = card.getByText('ホストごとの検知（3 件）')
      const details = hosts.closest('details')!
      expect(details).not.toHaveAttribute('open')
      fireEvent.click(hosts)
      expect(details).toHaveAttribute('open')
      const time = formatIsoInTimeZone(PDL_MEMBER.first_utc, 'UTC')
      for (const [name, text] of [['esx-a', time], ['esx-c', time]]) {
        expect(within(details).getByRole('button', {
          name: 'ここを起点にする', description: `PDL ${name} デバイス naa.600a ${text}`,
        })).toBeInTheDocument()
        expect(within(details).getByRole('button', {
          name: 'インシデントに追加', description: `PDL ${name} デバイス naa.600a ${text}`,
        })).toBeInTheDocument()
      }
      expect(within(details).getByText('esx-b')).toBeVisible()
      // 単独の検知は今のカードのまま。
      expect(patterns.getByRole('button', {
        name: 'ここを起点にする', description: `${DETECTED_PATTERN.title} esx-pattern`,
      })).toBeInTheDocument()
      fireEvent.click(anchor)
      await answer(1)
      expect(harness.calls[1].body.anchor).toBe('2026-03-22T00:05:00.000Z')
    })

    it('メンバーが上限で切れたときは、表示した件数と総数を添える', async () => {
      setup()
      renderTimeline()
      await answer(0, grouped([group({ host_count: 60, members_total: 60 })], 1))
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      expect(patterns.getByText('ホストごとの検知（60 件）')).toBeInTheDocument()
      expect(patterns.getByText('全 60 件のうち 3 件を表示しています')).toBeInTheDocument()
      // 畳んだままでは台数の近くに短い印「一部」だけを出し、説明は「ホストごとの検知」の中に置く（Issue #573 の PR D のレビュー）。
      const note = patterns.getByText('強調と追加は、ホストごとの検知 60 件のうち先頭の 3 件が対象です')
      expect(note).not.toBeVisible()
      expect(note.closest('details')).toBe(patterns.getByText('ホストごとの検知（60 件）').closest('details'))
      const mark = patterns.getByText('一部', { exact: false, selector: '.timeline-row__kind' })
      expect(mark).toBeVisible()
      expect(mark).toHaveTextContent('一部（強調と追加の対象はホストの一部。ホストごとの検知に説明があります）')
      fireEvent.click(patterns.getByText('ホストごとの検知（60 件）'))
      expect(note).toBeVisible()
    })

    it('開閉の状態は、更新で最初の時刻と ID が変わっても、タブを切り替えても保つ', async () => {
      setup()
      renderTimeline()
      await answer(0, grouped([group()], 1))
      const hostsDetails = async () => (
        await screen.findByText(/^ホストごとの検知（/)).closest('details')!
      fireEvent.click(await screen.findByText('ホストごとの検知（3 件）'))
      expect(await hostsDetails()).toHaveAttribute('open')
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      // 期間を広げてより前の検知が入ると、最初の時刻と group_id が変わる。
      const earlier = { ...members[0], entity_moid: 'host-0', entity_name: 'esx-0', first_utc: '2026-03-22T00:04:00Z' }
      await answer(1, grouped([group({
        group_id: 'fedcba9876543210', first_utc: '2026-03-22T00:04:00Z', host_count: 4, members_total: 4,
        members: [...members, earlier],
      })], 1))
      expect(await screen.findByText('ホストごとの検知（4 件）')).toBeInTheDocument()
      expect(await hostsDetails()).toHaveAttribute('open')
      openClueComparison()
      fireEvent.click(screen.getByRole('tab', { name: /検知と変更/ }))
      expect(await hostsDetails()).toHaveAttribute('open')
      // 別の対象（デバイス）のまとまりは閉じたまま。
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      await answer(2, grouped([group({ scope: { kind: 'device', moid: null, name: null, device_id: 'naa.other' } })], 1))
      expect(await screen.findByText('デバイス naa.other のホスト 3 台')).toBeInTheDocument()
      expect(await hostsDetails()).not.toHaveAttribute('open')
    })

    it('時刻の順の一覧は、まとまりを 1 件にし、省いた件数もまとまりを 1 件と数える（Issue #573 の PR D）', async () => {
      setup()
      renderTimeline()
      const response = grouped([group(), { kind: 'detection', detection: DETECTED_PATTERN }], 4)
      await answer(0, { ...response, highlights: { ...response.highlights, detected_patterns_total: 6 } })
      const summary = await screen.findByText(/^手掛かりを時刻の順に並べる/, { selector: 'summary' })
      fireEvent.click(summary)
      const chronology = within(summary.closest('details')!)
      const entries = chronology.getAllByRole('listitem').filter((item) => /障害パターン/.test(item.textContent ?? ''))
      expect(entries.map((item) => item.lastElementChild?.textContent)).toEqual([
        `${DETECTED_PATTERN.title}（esx-pattern）`, 'PDL（デバイス naa.600a のホスト 3 台）',
      ])
      expect(chronology.getByText('障害パターンはほかに 2 件あります。')).toBeVisible()
    })

    it('まとまりのカードから、全メンバーの行を強調する（Issue #573 の PR D）', async () => {
      setup()
      renderTimeline()
      const response = grouped([group()], 1)
      const pdlRow = (n: number, moid: string) => ({
        ...response.items[0], id: `event:${n}`, title: `PdlEvent ${n}`, timestamp_utc: '2026-03-22T00:05:00Z', end_utc: null,
        count: 1, entity_name: moid, entity_type: 'HostSystem', ref: { event_id: n, event_type: 'PdlEvent', entity_moid: moid },
      })
      await answer(0, { ...response, items: [...response.items, pdlRow(31, 'host-1'), pdlRow(32, 'host-2'), pdlRow(33, 'host-3')] })
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      const card = within(patterns.getByRole('group', { name: /^PDL デバイス naa\.600a のホスト 3 台/ }))
      const hosts = card.getByText('ホストごとの検知（3 件）')
      fireEvent.click(hosts)
      const highlight = within(hosts.closest('details')!).getByRole('button', { name: /^一覧の該当行を強調（3 行）/ })
      expect(highlight).toBeVisible()
      fireEvent.click(highlight)
      expect(highlights().map((row) => row.dataset.itemId).sort()).toEqual(['event:31', 'event:32', 'event:33'])
    })

    const pdlItems = (response: ReturnType<typeof grouped>, specs: [number, string][]) => [
      ...response.items,
      ...specs.map(([n, moid]) => ({
        ...response.items[0], id: `event:${n}`, title: `PdlEvent ${n}`, timestamp_utc: '2026-03-22T00:05:00Z', end_utc: null,
        count: 1, entity_name: moid, entity_type: 'HostSystem', ref: { event_id: n, event_type: 'PdlEvent', entity_moid: moid },
      })),
    ]

    it('畳んだ「ホストごとの検知」の中のメンバーのカードへも、開いてから戻る（Issue #573 の PR D のレビュー）', async () => {
      setup()
      renderTimeline()
      const response = grouped([group()], 1)
      await answer(0, { ...response, items: pdlItems(response, [[31, 'host-1'], [32, 'host-2'], [33, 'host-3']]) })
      const hosts = await screen.findByText('ホストごとの検知（3 件）')
      const details = hosts.closest('details')!
      fireEvent.click(hosts)
      const memberCard = within(details).getByText('esx-a').closest('li')!
      fireEvent.click(within(memberCard).getByRole('button', { name: /^一覧の行へ移動/ }))
      expect(highlights().map((row) => row.dataset.itemId)).toEqual(['event:31'])
      fireEvent.click(hosts)
      expect(details).not.toHaveAttribute('open')
      fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
      expect(details).toHaveAttribute('open')
      expect(memberCard).toHaveFocus()
    })

    it('まとまりを強調したあと、更新でメンバーが増えて終わりの時刻が延びても、まとまりのカードへ戻る（Issue #573 の PR D のレビュー）', async () => {
      setup()
      renderTimeline()
      const response = grouped([group()], 1)
      await answer(0, { ...response, items: pdlItems(response, [[31, 'host-1'], [32, 'host-2'], [33, 'host-3']]) })
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      const card = within(patterns.getByRole('group', { name: /^PDL デバイス naa\.600a のホスト 3 台/ }))
      fireEvent.click(card.getByText('ホストごとの検知（3 件）'))
      fireEvent.click(card.getByRole('button', { name: /^一覧の該当行を強調（3 行）/ }))
      fireEvent.click(card.getByText('ホストごとの検知（3 件）'))
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      // あとのメンバーが加わり、終わりの時刻が延びる。デバイス ID の大文字と小文字も変わる。
      const added = { ...members[0], entity_moid: 'host-4', entity_name: 'esx-d', event_ids: [35], first_utc: '2026-03-22T00:09:00Z', last_utc: '2026-03-22T00:09:00Z' }
      const next = grouped([group({
        group_id: 'fedcba9876543210', last_utc: '2026-03-22T00:09:00Z', host_count: 4, members_total: 4, event_count: 5,
        scope: { kind: 'device', moid: null, name: null, device_id: 'NAA.600A' }, members: [...members, added],
      })], 1)
      await answer(1, { ...next, items: pdlItems(next, [[31, 'host-1'], [32, 'host-2'], [33, 'host-3'], [35, 'host-4']]) })
      expect(await screen.findByText('ホストごとの検知（4 件）')).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: '手掛かりに戻る', exact: true }))
      const groupCard = screen.getByText('ホストごとの検知（4 件）').closest('details')!.closest('li')!
      expect(groupCard).toHaveFocus()
      expect(screen.getByText('ホストごとの検知（4 件）').closest('details')).not.toHaveAttribute('open')
    })

    it('連鎖の上限で 2 つに分かれた同じデバイスのまとまりは、別々に開閉する', async () => {
      setup()
      renderTimeline()
      const later = group({
        group_id: 'aaaaaaaaaaaaaaaa', first_utc: '2026-03-22T00:30:00Z', last_utc: '2026-03-22T00:31:00Z',
        members: members.map((m) => ({ ...m, first_utc: '2026-03-22T00:30:00Z', last_utc: '2026-03-22T00:30:00Z' })),
      })
      await answer(0, grouped([later, group()], 2))
      const all = () => screen.getAllByText('ホストごとの検知（3 件）').map((summary) => summary.closest('details')!)
      fireEvent.click(screen.getAllByText('ホストごとの検知（3 件）')[1])
      expect(all().map((d) => d.hasAttribute('open'))).toEqual([false, true])
      // 同じ対象の 2 枚のカードの操作は、期間（最初の時刻）を含む説明で見分ける（Issue #573 の PR D のレビュー）。
      const descriptions = screen.getAllByRole('button', { name: 'インシデントに追加', description: /^PDL デバイス naa\.600a のホスト 3 台/ })
        .map((button) => button.getAttribute('aria-describedby')!.split(' ').map((id) => document.getElementById(id)?.textContent).join(' '))
      expect(new Set(descriptions).size).toBe(2)
    })

    it('更新で最初の時刻と ID が変わっても、まとまりのカードを作り直さず、焦点と開閉を保つ', async () => {
      setup()
      renderTimeline()
      await answer(0, grouped([group()], 1))
      fireEvent.click(await screen.findByText('ホストごとの検知（3 件）'))
      const anchor = screen.getByRole('button', { name: 'ここを起点にする', description: /^PDL デバイス naa\.600a のホスト 3 台 / })
      anchor.focus()
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      // 更新ボタンを押すと焦点が移るので、押したあとで見出しのボタンへ戻してから応答を返す。
      anchor.focus()
      await answer(1, grouped([group({
        group_id: 'fedcba9876543210', first_utc: '2026-03-22T00:04:00Z', host_count: 4, members_total: 4,
        members: [...members, { ...members[0], entity_moid: 'host-0', entity_name: 'esx-0', first_utc: '2026-03-22T00:04:00Z' }],
      })], 1))
      expect(await screen.findByText('ホストごとの検知（4 件）')).toBeInTheDocument()
      expect(anchor).toBeInTheDocument()
      expect(anchor).toHaveFocus()
      expect(screen.getByText('ホストごとの検知（4 件）').closest('details')).toHaveAttribute('open')
    })

    it('行が null のとき（保存済みの古い結果など）は、今の検知からカードを作る', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ highlights: {
        ...populated().highlights,
        detected_patterns: members, detected_patterns_total: 3,
        detected_pattern_rows: null, detected_pattern_rows_total: null,
      } }))
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      for (const name of ['esx-a', 'esx-b', 'esx-c']) expect(patterns.getByText(name)).toBeVisible()
      expect(patterns.queryByText(/ホストごとの検知/)).not.toBeInTheDocument()
      expect(screen.getByRole('tab', { name: /検知と変更（障害 3・/ })).toBeInTheDocument()
    })

    describe('クラスタのまとまり（PR B2）', () => {
      const clusterMembers = members.map((m) => ({ ...m, device_id: 'mpx.vmhba1:C0:T0:L0' }))
      const cluster = (overrides: Record<string, unknown> = {}) => group({
        group_id: 'c1c1c1c1c1c1c1c1', scope: { kind: 'cluster', moid: 'domain-c8', name: 'cl01', device_id: null },
        members: clusterMembers, relations_observed_at: '2026-03-22T00:00:00Z', relations_status: 'ok',
        candidate_datastores: { total: 2, items: [{ moid: 'datastore-1', name: 'ds-shared-01' }, { moid: 'datastore-2', name: 'ds-shared-02' }] },
        ...overrides,
      })

      it('クラスタとホストの台数、関係の観測の時刻、候補のデータストアの名前を出す', async () => {
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
        setup()
        renderTimeline()
        await answer(0, grouped([cluster()], 1))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        const card = within(patterns.getByRole('group', { name: /^PDL クラスタ cl01 のホスト 3 台 / }))
        expect(card.getByText('クラスタ cl01 のホスト 3 台')).toBeVisible()
        // 観測に問題が無いときの所属の時刻は、カードを軽くするため「説明」の中に置く。
        const okLine = card.getByText(`クラスタの所属: ${formatIsoInTimeZone('2026-03-22T00:00:00Z', 'UTC')} の観測による`)
        expect(okLine).not.toBeVisible()
        // メンバーのカードにも「説明」があるので、まとまりの見出しの「説明」（最初のもの）を開く。
        fireEvent.click(card.getAllByText('説明', { selector: 'summary' })[0])
        expect(okLine).toBeVisible()
        expect(okLine.closest('details')!.querySelector('summary')!.textContent).toBe('説明')
        expect(card.getByText('候補のデータストア（全ホストがマウント。原因とは限りません）: ds-shared-01、ds-shared-02')).toBeVisible()
        expect(card.queryByText(/観測の間が空いて/)).not.toBeInTheDocument()
        // 見出しの「ここを起点にする」も、クラスタの対象で見分けられる。
        expect(card.getByRole('button', { name: 'ここを起点にする', description: /^PDL クラスタ cl01 のホスト 3 台 / })).toBeInTheDocument()
      })

      it('名前の無いクラスタは moid を出し、候補が 4 件以上なら件数だけ、共通が無ければそう書く', async () => {
        setup()
        renderTimeline()
        await answer(0, grouped([
          cluster({ scope: { kind: 'cluster', moid: 'domain-c8', name: null, device_id: null }, candidate_datastores: { total: 12, items: [] } }),
          cluster({
            group_id: 'c2c2c2c2c2c2c2c2', pattern_id: 'apd-timeout', title: 'APD',
            scope: { kind: 'cluster', moid: 'domain-c9', name: 'cl02', device_id: null }, candidate_datastores: { total: 0, items: [] },
          }),
        ], 2))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        const first = within(patterns.getByRole('group', { name: /^PDL クラスタ domain-c8 のホスト 3 台 / }))
        expect(first.getByText('候補のデータストア: 全ホストがマウントするものが 12 件（4 件以上のため名前は出しません）')).toBeVisible()
        const second = within(patterns.getByRole('group', { name: /^APD クラスタ cl02 のホスト 3 台 / }))
        expect(second.getByText('候補のデータストア: 全ホストに共通するものはありません')).toBeVisible()
      })

      it('観測が離れていれば注記し、保持期間の境目で観測が無ければそう書く。候補の無いまとまりは候補を出さない', async () => {
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
        setup()
        renderTimeline()
        await answer(0, grouped([
          cluster({ relations_status: 'stale', candidate_datastores: null }),
          cluster({
            group_id: 'c3c3c3c3c3c3c3c3', pattern_id: 'host-conn-flapping', title: '切断',
            scope: { kind: 'cluster', moid: 'domain-c9', name: 'cl02', device_id: null },
            relations_observed_at: null, relations_status: 'stale', candidate_datastores: null,
          }),
        ], 2))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        const stale = within(patterns.getByRole('group', { name: /^PDL クラスタ cl01 のホスト 3 台 / }))
        expect(stale.getByText(
          `クラスタの所属: ${formatIsoInTimeZone('2026-03-22T00:00:00Z', 'UTC')} の観測による（観測の間が空いているため、所属が変わっていた可能性があります）`,
        )).toBeVisible()
        expect(stale.queryByText(/候補のデータストア/)).not.toBeInTheDocument()
        const boundary = within(patterns.getByRole('group', { name: /^切断 クラスタ cl02 のホスト 3 台 / }))
        expect(boundary.getByText('クラスタの所属: 保持期間の境目のため観測の時刻が分かりません')).toBeVisible()
      })

      it('一部のホストだけ観測が分からないときは分かった時刻に添え、知らない状態は断定しない', async () => {
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
        setup()
        renderTimeline()
        await answer(0, grouped([
          cluster({ relations_status: 'stale', relations_unobserved_hosts: 1, candidate_datastores: null }),
          cluster({
            group_id: 'c4c4c4c4c4c4c4c4', pattern_id: 'host-conn-flapping', title: '切断',
            scope: { kind: 'cluster', moid: 'domain-c9', name: 'cl02', device_id: null },
            relations_status: 'something-new', candidate_datastores: null,
          }),
        ], 2))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        const time = formatIsoInTimeZone('2026-03-22T00:00:00Z', 'UTC')
        const partial = within(patterns.getByRole('group', { name: /^PDL クラスタ cl01 のホスト 3 台 / }))
        expect(partial.getByText(`クラスタの所属: ${time} の観測による（一部のホストは保持期間の境目のため観測の時刻が分かりません）`)).toBeVisible()
        const unknown = within(patterns.getByRole('group', { name: /^切断 クラスタ cl02 のホスト 3 台 / }))
        expect(unknown.getByText(`クラスタの所属: ${time} の観測（観測の状態は不明です）`)).toBeVisible()
      })

      it('デバイスのまとまりと B1 の形の応答には、関係の時刻と候補を出さない', async () => {
        setup()
        renderTimeline()
        await answer(0, grouped([group()], 1))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        expect(patterns.getByText('デバイス naa.600a のホスト 3 台')).toBeVisible()
        expect(patterns.queryByText(/クラスタの所属/)).not.toBeInTheDocument()
        expect(patterns.queryByText(/候補のデータストア/)).not.toBeInTheDocument()
      })

      it('開閉の状態はクラスタの moid で持ち、別のクラスタのまとまりは閉じたまま', async () => {
        setup()
        renderTimeline()
        await answer(0, grouped([cluster()], 1))
        const hostsDetails = async () => (await screen.findByText(/^ホストごとの検知（/)).closest('details')!
        fireEvent.click(await screen.findByText('ホストごとの検知（3 件）'))
        fireEvent.click(screen.getByRole('button', { name: '更新' }))
        // 名前が変わっても、moid が同じなら同じまとまり。
        await answer(1, grouped([cluster({ group_id: 'ffffffffffffffff', scope: { kind: 'cluster', moid: 'domain-c8', name: 'cl01-renamed', device_id: null } })], 1))
        expect(await screen.findByText('クラスタ cl01-renamed のホスト 3 台')).toBeInTheDocument()
        expect(await hostsDetails()).toHaveAttribute('open')
        fireEvent.click(screen.getByRole('button', { name: '更新' }))
        await answer(2, grouped([cluster({ scope: { kind: 'cluster', moid: 'domain-c9', name: 'cl01', device_id: null } })], 1))
        expect(await screen.findByText('クラスタ cl01 のホスト 3 台')).toBeInTheDocument()
        expect(await hostsDetails()).not.toHaveAttribute('open')
      })
    })

    describe('デバイスのまとまりのデータストア（PR G）', () => {
      const LABEL = '検知の時点の記録で、このデバイスに載っていたデータストア（名前は今のもの）'
      const datastores = (n: number) => Array.from({ length: n }, (_, i) => ({ moid: `datastore-${i}`, name: `vol-${i}` }))

      it('対応の表で分かったデータストアの名前を出し、10 件を超えた分は件数にする', async () => {
        setup()
        renderTimeline()
        await answer(0, grouped([
          group({ device_datastores: { total: 2, items: datastores(2), stale: false } }),
          group({
            group_id: 'bbbbbbbbbbbbbbbb', scope: { kind: 'device', moid: null, name: null, device_id: 'naa.600b' },
            device_datastores: { total: 12, items: datastores(10), stale: true },
          }),
        ], 2))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        const first = within(patterns.getByRole('group', { name: /^PDL デバイス naa\.600a のホスト 3 台 / }))
        expect(first.getByText(`${LABEL}: vol-0、vol-1`)).toBeVisible()
        expect(first.queryByText(/古い可能性があります/)).not.toBeInTheDocument()
        const second = within(patterns.getByRole('group', { name: /^PDL デバイス naa\.600b のホスト 3 台 / }))
        expect(second.getByText(`${LABEL}: ${datastores(10).map((d) => d.name).join('、')}、ほか 2 件`)).toBeVisible()
        // 対応のジョブが止まっていたときは、事実だけを添える。
        expect(second.getByText('対応の記録が止まっていたため、古い可能性があります')).toBeVisible()
        // デバイスのまとまりなので、クラスタの候補とは書かない。
        expect(patterns.queryByText(/候補のデータストア/)).not.toBeInTheDocument()
      })

      it('項目が無い・null の応答（前の結果）では出さない', async () => {
        setup()
        renderTimeline()
        await answer(0, grouped([group({ device_datastores: null })], 1))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        expect(patterns.getByText('デバイス naa.600a のホスト 3 台')).toBeVisible()
        expect(patterns.queryByText(/このデバイスに載っていた/)).not.toBeInTheDocument()
      })
    })

    describe('過去の検知（Issue #574）', () => {
      const SINCE = '2026-02-01T00:00:00Z'
      const recorded = (count: number, extra: Record<string, unknown> = {}) => ({
        status: 'recorded', reason: null, count, last_first_utc: count > 0 ? '2026-03-01T00:00:00Z' : null,
        last_last_utc: count > 0 ? '2026-03-01T00:10:00Z' : null, recorded_since: SINCE, window_days: 90, ...extra,
      })
      const day = (iso: string) => historyDate(iso, 'UTC')
      const short = (iso: string) => historyShortTime(iso, 'UTC')

      it('単独の検知とまとまりに 1 行ずつ出し、まとまりは「まとまりとして」、メンバーは上位の検知の回数を添える', async () => {
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
        setup()
        renderTimeline()
        const single = { ...DETECTED_PATTERN, history: recorded(2) }
        await answer(0, populated({ highlights: {
          ...populated().highlights,
          // host-1 は上位の一覧にあり、回数を引ける。host-2・host-3 は引けない（何も出さない）。
          detected_patterns: [{ ...members[0], history: recorded(3) }, single], detected_patterns_total: 4,
          detected_pattern_rows: [group({ history: recorded(0) }), { kind: 'detection', detection: single }],
          detected_pattern_rows_total: 2,
        } }))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        const card = within(patterns.getByRole('group', { name: /^PDL デバイス naa\.600a のホスト 3 台 / }))
        expect(card.getByText(`過去の検知: まとまりとしては、${day(SINCE)} 以降の記録で初めて`)).toBeVisible()
        fireEvent.click(card.getByText('ホストごとの検知（3 件）'))
        expect(card.getByText(`過去の検知: ${day(SINCE)} 以降に約 3 回（前回 ${short('2026-03-01T00:00:00Z')}）`)).toBeVisible()
        expect(card.getAllByText(/^過去の検知:/)).toHaveLength(2)
        const line = patterns.getByText(`過去の検知: ${day(SINCE)} 以降に約 2 回（前回 ${short('2026-03-01T00:00:00Z')}）`)
        expect(line).toBeVisible()
        // 日時の全体は title と「説明」の中に置く。
        const detail = `記録の始まり ${formatIsoInTimeZone(SINCE, 'UTC', { omitSeconds: true })}。`
        expect(line.getAttribute('title')).toContain(detail)
        expect(patterns.getAllByText((content) => content.includes(detail)).length).toBeGreaterThan(1)
        // 単独の検知とメンバーの回数の行そのものが、そのパターンで絞った対象の詳細の一覧へのリンク（Issue #574 の PR C2）。
        // 名前は見えている文にホスト名を足す（同じ文の行が並んでも見分ける）。まとまりの行はリンクにしない。
        const singleLink = patterns.getByRole('link', {
          name: `${line.textContent}（${DETECTED_PATTERN.entity_name} の過去の検知の一覧を開く）`,
        })
        expect(singleLink).toBe(line.closest('a'))
        expect(singleLink).toHaveAttribute(
          'href', `#/entity/${VC}/${DETECTED_PATTERN.entity_moid}?pattern=${DETECTED_PATTERN.pattern_id}`,
        )
        expect(card.getByRole('link', { name: /^過去の検知: .*（esx-a の過去の検知の一覧を開く）$/ }))
          .toHaveAttribute('href', `#/entity/${VC}/host-1?pattern=${members[0].pattern_id}`)
        expect(card.getAllByRole('link', { name: /^過去の検知:/ })).toHaveLength(1)
        expect(card.getByText(/^過去の検知: まとまりとしては/).closest('a')).toBeNull()
        expect(patterns.queryByRole('link', { name: '過去の検知を見る' })).not.toBeInTheDocument()
        // 目安であることと、原因が同じとは限らないことは「説明」の中に書く。
        expect(patterns.getAllByText(/原因が同じとは限りません/).length).toBeGreaterThan(0)
        expect(patterns.queryByText(/0 回/)).not.toBeInTheDocument()
      })

      it('記録していないときは理由を出し、「初めて」と書かない', async () => {
        setup()
        renderTimeline()
        const single = { ...DETECTED_PATTERN, history: { ...recorded(0), status: 'not_recorded', reason: 'stale', count: null } }
        await answer(0, grouped([{ kind: 'detection', detection: single }], 1))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        expect(patterns.getByText('過去の検知: 回数は不明（記録ジョブが動いていない）')).toBeVisible()
        expect(patterns.queryByText(/初めて/)).not.toBeInTheDocument()
        // 記録していなくても、止める前の行が残っていることがあるので一覧へのリンクにする（PR C2）
        expect(patterns.getByText('過去の検知: 回数は不明（記録ジョブが動いていない）').closest('a'))
          .toHaveAttribute('href', `#/entity/${VC}/${DETECTED_PATTERN.entity_moid}?pattern=${DETECTED_PATTERN.pattern_id}`)
      })

      it('history の無い結果（保存済みの古い結果）では出さない', async () => {
        setup()
        renderTimeline()
        await answer(0, grouped([group(), { kind: 'detection', detection: DETECTED_PATTERN }], 2))
        const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
        expect(patterns.getByText('デバイス naa.600a のホスト 3 台')).toBeVisible()
        expect(patterns.queryByText(/^過去の検知:/)).not.toBeInTheDocument()
      })
    })
  })

  it('検知が 0 件でも省いたパターンの名前を出し、更新しても定義を取り直さない', async () => {
    setup()
    const loadDefinitions = vi.fn(() => jsonResponse([{
      id: 'apd-timeout', title: 'APD のタイムアウト', description: 'APD がタイムアウトに達しました。',
      level: 'critical', kind: 'sequence', steps: [
        { event_types: ['esx.problem.storage.apd.start'] }, { event_types: ['esx.problem.storage.apd.timeout'] },
      ], within_minutes: 10, min_count: null,
    }]))
    harness.extra.set('/api/event-patterns', loadDefinitions)
    renderTimeline()
    const response = emptyViewResponse({ highlights: {
      ...emptyViewResponse().highlights, detected_patterns: [], detected_patterns_total: 0, omitted_patterns: ['apd-timeout'],
    } })
    await answer(0, response)
    expect(await screen.findByText(/件数が多すぎるため判定しなかったパターンがあります.*APD のタイムアウト/)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '検知した障害パターン' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, response)
    expect(loadDefinitions).toHaveBeenCalledTimes(1)
  })

  it('定義の取得に失敗したときは省いたパターンの ID を出す', async () => {
    setup()
    const loadDefinitions = vi.fn(() => jsonResponse({ detail: '取得できません' }, 500))
    harness.extra.set('/api/event-patterns', loadDefinitions)
    renderTimeline()
    await answer(0, populated({ highlights: { ...populated().highlights, omitted_patterns: ['apd-timeout'] } }))
    await waitFor(() => expect(loadDefinitions).toHaveBeenCalledTimes(1))
    expect(await screen.findByText(/件数が多すぎるため判定しなかったパターンがあります.*apd-timeout/)).toBeInTheDocument()
  })

  describe('初めて警告以上で出たログの型', () => {
    const card = async () => {
      openClueComparison()
      return within(await screen.findByRole('region', { name: '初めて警告以上で出たログの型' }))
    }
    const utcFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'short', timeStyle: 'medium', timeZone: 'UTC' })

    it.each([
      { highlights: { new_log_patterns: null }, message: '判定していません' },
      {
        highlights: { new_log_patterns: [], new_log_patterns_total: 4, log_patterns_backfill_pending: true },
        message: 'ログの型を埋め戻し中のため判定していません',
      },
      { highlights: { new_log_patterns: [] }, message: 'この期間に該当する型はありません（判定済み）' },
    ])('判定の状態を表示する（$message）', async ({ highlights, message }) => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights }))
      expect((await card()).getByText(message)).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: '初出と平常比較（未判定）', selected: true })).toBeVisible()
    })

    it('ログを選んでいない空の結果ではログの型を出さず、手掛かりに空の理由を表示する', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&sources=metric')
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      await screen.findByText('この期間に出来事はありません。')
      openClueComparison()
      const clues = within(screen.getByRole('region', { name: '自動で見つけた手掛かり' }))
      expect(clues.queryByRole('region', { name: '初めて警告以上で出たログの型' })).not.toBeInTheDocument()
      expect(clues.getByText(/^この期間の出来事は 0 件です/)).toBeVisible()
    })

    it('慣らし中の出どころと保持期間の注記を表示する', async () => {
      setup()
      renderTimeline()
      const warmingUp = Array.from({ length: 20 }, (_, i) => ({
        vcenter_id: VC,
        vcenter_name: 'vc-warmup',
        source_id: `source-${i}`,
        host: `esx-warmup-${i}`,
        log_kind: 'hostd',
        warmup_ends_at: '2026-03-23T10:00:00Z',
      }))
      await answer(0, emptyViewResponse({ highlights: {
        new_log_patterns: [],
        log_patterns_warming_up: warmingUp,
        log_patterns_warming_up_total: 23,
        new_log_patterns_out_of_retention: true,
      } }))
      const content = await card()
      expect(content.getByText(/慣らし期間中/)).toBeInTheDocument()
      expect(content.getByText(/esx-warmup-0.*vc-warmup.*hostd/)).toHaveTextContent(
        utcFormat.format(new Date('2026-03-23T10:00:00Z')),
      )
      expect(content.getByText('ほかに 3 件')).toBeInTheDocument()
      expect(content.getByText(/ログの保持期間/)).toBeInTheDocument()
      expect(content.getByText('判定できた範囲に該当する型はありません')).toBeInTheDocument()
    })

    it('型を表示し、表示中の結果の期間でログを開き、最初の時刻を起点にできる', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: {
        new_log_patterns: [NEW_LOG_PATTERN_EXAMPLE],
        new_log_patterns_total: 4,
      } }))
      const content = await card()
      expect(content.getByText('ほかに 3 件')).toBeInTheDocument()
      const item = content.getByText('Storage retry took <DURATION>').closest('li')
      expect(item).toHaveTextContent(/vmkernel.*esx01.example.com.*esx02.example.com.*vc-pattern.*3 件/)
      expect(item).toHaveTextContent(utcFormat.format(new Date('2026-03-22T00:10:00Z')))
      // 行のレベル（ログは 1 段下げる）と区別できるよう、ログの重大度だと見出しを付ける（Issue #550）
      expect(item).toHaveTextContent(/重大度\s*警告/)
      const href = content.getByRole('link', { name: /ログで開く/ }).getAttribute('href')!
      expect(href.split('?')[0]).toBe('#/logs')
      expect(Object.fromEntries(new URLSearchParams(href.split('?')[1]))).toEqual({
        vcenter_id: VC, pattern_key: 'v1:retry',
        from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z',
      })
      fireEvent.click(content.getByRole('button', { name: /ここを起点にする/ }))
      await answer(1)
      expect(harness.calls[1].body.anchor).toBe('2026-03-22T00:10:00.000Z')
    })
  })

  describe('平常との比較', () => {
    const card = async (name: string) => {
      openClueComparison()
      return within(await screen.findByRole('region', { name }))
    }
    const band = { low: 2, median: 3.25, high: 4.5, weeks: 4 }
    const EVENT_TYPE = {
      vcenter_id: VC, vcenter_name: 'vc-base', event_type: 'vim.event.BaseEvent', count: 9, band,
      hour_start_utc: '2026-03-22T00:00:00Z',
    }
    const METRIC = {
      vcenter_id: VC, vcenter_name: 'vc-base', entity_moid: 'host-1', entity_name: 'esx-base',
      metric_key: 'host.cpu.usage_pct', value: 91, direction: 'high', band: { low: 10, median: 20, high: 30, weeks: 4 },
      hour_start_utc: null,
    }
    const LOG_HOST = {
      vcenter_id: VC, vcenter_name: 'vc-base', host: 'esx-log', error_count: 12, band, hour_start_utc: '2026-03-22T00:00:00Z',
    }
    const okHighlights = (overrides: Record<string, unknown> = {}) => ({
      baseline_status: 'ok', baseline_weeks: 4,
      unusual_event_types: [EVENT_TYPE], unusual_event_types_total: 1,
      unusual_metrics: [METRIC], unusual_metrics_total: 1,
      unusual_log_hosts: [LOG_HOST], unusual_log_hosts_total: 1,
      ...overrides,
    })

    it.each([
      ['warming_up', '比べられる過去の週が足りないため判定していません（ならし中）', '平常との比較はならし中'],
      ['disabled', '平常との比較は無効です（BASELINE_ENABLED=false）', '平常との比較は無効'],
      ['window_too_long', '期間が 7 日を超えるため判定していません', '平常との比較は未判定（期間が長い）'],
      ['out_of_range', '比べる過去が集計の保持期間より古いため判定していません', '平常との比較は未判定（保持期間外）'],
    ])('判定していない状態（%s）の文言とまとめを表示する', async (status, text, summary) => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: { baseline_status: status, new_log_patterns: [] } }))
      expect((await card('平常との比較')).getByText(text)).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: '初出と平常比較（未判定）', selected: true })).toBeVisible()
      expect(within(screen.getByRole('region', { name: '自動で見つけた手掛かり' })).getByText(summary, {
        exact: false, selector: '.timeline-highlights__summary > p',
      })).toBeVisible()
    })

    it('平常の範囲・時間帯・リンクを表示し、まとめにも件数を出す', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({
        omitted_sources: [{ source: 'log', reason: 'too_many_rows' }],
        highlights: okHighlights({
          unusual_event_types_total: 3,
          new_log_patterns: [NEW_LOG_PATTERN_EXAMPLE],
          new_log_patterns_total: 4,
        }),
      }))
      const events = await card('平常より多いイベント種別')
      const item = events.getByText('vim.event.BaseEvent').closest('li')!
      expect(item).toHaveTextContent('vc-base・9 件・平常 2〜4.5 件（中央値 3.3、4 週）')
      expect(item).toHaveTextContent(`${formatIsoInTimeZone('2026-03-22T00:00:00Z', 'UTC')} の 1 時間`)
      expect(events.getByText('ほかに 2 件')).toBeInTheDocument()
      const href = events.getByRole('link', { name: /イベントで開く/ }).getAttribute('href')!
      expect(href.split('?')[0]).toBe('#/events')
      expect(Object.fromEntries(new URLSearchParams(href.split('?')[1]))).toEqual({
        vcenter_id: VC, event_type: 'vim.event.BaseEvent', min_score: '0',
        from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z',
      })
      const metric = (await card('平常から外れた指標')).getByText('esx-base').closest('li')!
      expect(metric).toHaveTextContent('host.cpu.usage_pct')
      expect(metric).toHaveTextContent('91（平常より多い）・平常 10〜30（中央値 20、4 週）・期間全体')
      const logs = await card('エラーログが多いホスト')
      expect(screen.getByRole('tab', { name: '初出と平常比較（9 件）', selected: true })).toBeVisible()
      expect(screen.getByText('一覧のログは件数の上限を超えたため取得していません。')).toBeVisible()
      expect(screen.getByRole('region', { name: '初めて警告以上で出たログの型' })).toHaveTextContent('Storage retry took <DURATION>')
      const logHref = logs.getByRole('link', { name: /ログで開く/ }).getAttribute('href')!
      expect(logHref.split('?')[0]).toBe('#/logs')
      expect(new URLSearchParams(logHref.split('?')[1]).get('to')).toBe('2026-03-22T01:00:00.000Z')
      expect(screen.getByText('平常との比較は、直近 4 週の同じ曜日・同じ時間帯と比べています。')).toBeInTheDocument()
      expect(screen.getByText(/平常より多い種別 3 件・平常から外れた指標 1 件・エラーログが多いホスト 1 件/)).toBeInTheDocument()
    })

    it('平常と異なるイベント・指標・ログのカードと一覧の行を行き来できる', async () => {
      setup()
      renderTimeline()
      const items = [
        { ...populated().items[0], ref: { event_type: EVENT_TYPE.event_type } },
        { ...METRIC_ITEM_EXAMPLE, vcenter_id: VC, ref: { entity_moid: METRIC.entity_moid, metric_key: METRIC.metric_key } },
        { ...LOG_ITEM_EXAMPLE, vcenter_id: VC, entity_name: LOG_HOST.host, timestamp_utc: '2026-03-22T00:20:00Z', end_utc: null },
      ]
      await answer(0, populated({ items, highlights: okHighlights({ new_log_patterns: [NEW_LOG_PATTERN_EXAMPLE] }) }))
      const cases = [
        ['平常より多いイベント種別', /VmPoweredOffEvent/],
        ['平常から外れた指標', /CPU 使用率がしきい値/],
        ['エラーログが多いホスト', /vmkernel/],
      ] as const
      for (const [name, title] of cases) {
        const group = await card(name)
        fireEvent.click(group.getByRole('button', { name: /^一覧の行へ移動/ }))
        const button = await rowButton(title)
        expect(button).toHaveFocus()
        const link = within(button.closest('li')!).getByRole('button', { name: `手掛かり: ${name}`, exact: true })
        fireEvent.click(link)
        expect(group.getByRole('listitem')).toHaveFocus()
      }
      const newLogs = within(screen.getByRole('region', { name: '初めて警告以上で出たログの型' }))
      expect(newLogs.getByRole('link', { name: 'ログで開く' })).toBeVisible()
      expect(newLogs.queryByRole('button', { name: /^一覧の/ })).not.toBeInTheDocument()
    })

    it('期間全体の行は表示中の期間でリンクを作る', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: okHighlights({
        unusual_event_types: [{ ...EVENT_TYPE, hour_start_utc: null }],
      }) }))
      const events = await card('平常より多いイベント種別')
      expect(events.getByText('vim.event.BaseEvent').closest('li')).toHaveTextContent('期間全体')
      const params = new URLSearchParams(events.getByRole('link', { name: /イベントで開く/ }).getAttribute('href')!.split('?')[1])
      expect(params.get('from')).toBe('2026-03-22T00:00:00Z')
      expect(params.get('to')).toBe('2026-03-22T01:00:00Z')
    })

    it('判定した結果が空なら、該当なしを表示する。判定していない一覧のカードは出さない', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: okHighlights({
        unusual_event_types: [], unusual_log_hosts: null, unusual_metrics: null,
      }) }))
      expect((await card('平常より多いイベント種別')).getByText('この期間に該当するものはありません（判定済み）')).toBeInTheDocument()
      expect(screen.queryByRole('region', { name: '平常から外れた指標' })).not.toBeInTheDocument()
      expect(screen.queryByRole('region', { name: 'エラーログが多いホスト' })).not.toBeInTheDocument()
    })

    it('指標を省いたときは、リストが無くても理由を表示する', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: okHighlights({ unusual_metrics: null, unusual_metrics_omitted: true }) }))
      expect((await card('平常から外れた指標')).getByText(/系列が多すぎるため判定を省きました（BASELINE_METRIC_KEYS/)).toBeInTheDocument()
      expect(screen.getByText(/平常との比較で指標を省略/)).toBeInTheDocument()
    })

    const hint = '対象を絞っていても、イベント種別は vCenter 全体で比べています。'

    it('対象で絞っていなければ、vCenter 全体で比べている旨は出さない', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: okHighlights() }))
      await card('平常より多いイベント種別')
      expect(screen.queryByText(hint)).not.toBeInTheDocument()
    })

    it('対象で絞っているときは、イベント種別は vCenter 全体で比べている旨を表示する', async () => {
      window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({ highlights: okHighlights() }))
      expect((await card('平常より多いイベント種別')).getByText(hint)).toBeInTheDocument()
    })
  })

  describe('構成変更のハイライトと一覧', () => {
    const card = async () => within(await screen.findByRole('region', { name: '構成変更' }))
    const highlights = (overrides: Record<string, unknown> = {}) => ({
      ...populated().highlights,
      config_changes: [CONFIG_CHANGE],
      config_changes_total: 1,
      config_change_counts: { vm_reconfigure: 1 },
      ...overrides,
    })

    it('種類ごとの集計と変更の詳細を障害パターンの隣に表示する', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ highlights: highlights({
        detected_patterns: [DETECTED_PATTERN],
        detected_patterns_total: 1,
      }) }))
      const region = await screen.findByRole('region', { name: '構成変更' })
      expect(region.previousElementSibling).toBe(screen.getByRole('region', { name: '検知した障害パターン' }))
      const content = within(region)
      expect(content.getByText(/VM の構成変更.*1 件/)).toBeInTheDocument()
      const change = content.getByText('VM の構成変更').closest('li')
      expect(change).toHaveTextContent('vm-change')
      expect(change).toHaveTextContent('vc-change')
      expect(change).toHaveTextContent('operator-a、operator-b')
      expect(change).toHaveTextContent(/12:08:00.*～.*12:10:00/)
      expect(change).toHaveTextContent('3 件')
      expect(content.queryByText(/全 .* 件のうち/)).not.toBeInTheDocument()
      expect(content.queryByText('古い構成変更は省きました')).not.toBeInTheDocument()
    })

    it('新しい 20 件の対象外も種類別に数え、古い構成変更の省略を別に伝える', async () => {
      setup()
      renderTimeline()
      const changes = Array.from({ length: 20 }, (_, index) => ({
        ...CONFIG_CHANGE, entity_moid: `vm-${index}`, event_ids: [100 + index],
      }))
      await answer(0, populated({ highlights: highlights({
        config_changes: changes,
        config_changes_total: 27,
        config_change_counts: { future_kind: 2, permission: 1, vm_reconfigure: 24 },
        config_changes_truncated: true,
      }) }))
      const content = await card()
      expect(content.getByText(/24 件/)).toHaveTextContent(
        /^VM の構成変更 24 件・権限とロールの変更 1 件・future_kind 2 件$/,
      )
      expect(content.getByText('全 27 件のうち、新しい 20 件を表示しています')).toBeInTheDocument()
      expect(content.getByText('古い構成変更は省きました')).toBeInTheDocument()
    })

    it('項目にはサーバの表示名を使い、省略の案内には実際の表示件数を出す', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ highlights: highlights({
        config_changes: [{ ...CONFIG_CHANGE, label: '仮想マシンの再構成' }],
        config_changes_total: 2,
        config_change_counts: { vm_reconfigure: 2 },
      }) }))
      const content = await card()
      expect(content.getByText('仮想マシンの再構成')).toBeInTheDocument()
      expect(content.getByText('VM の構成変更 2 件')).toBeInTheDocument()
      expect(content.getByText('全 2 件のうち、新しい 1 件を表示しています')).toBeInTheDocument()
    })

    it.each([
      [[], null, 'この期間に構成変更はありません（判定済み）'],
      [[], CONFIG_CHANGE.last_utc, '起点までに構成変更はありません（判定済み）'],
      [null, null, '判定していません'],
    ])('変更の詳細が無いときに状態を表示する（%j、起点 %s）', async (config_changes, anchor, message) => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse({
        anchor_utc: anchor,
        highlights: { config_changes },
      }))
      expect((await card()).getByText(message)).toBeInTheDocument()
    })

    it('イベントを種別から外した結果にはカードを表示しない', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ highlights: highlights() }))
      await card()
      fireEvent.click(screen.getByLabelText('イベント'))
      loadDraft()
      await answer(1, emptyViewResponse({ highlights: { config_changes: null } }))
      expect(harness.calls[1].body.sources).not.toContain('event')
      expect(screen.queryByRole('region', { name: '構成変更' })).not.toBeInTheDocument()
    })

    it('変更を指定して最後の時刻を起点にする', async () => {
      setup()
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
      renderTimeline()
      await answer(0, populated({ highlights: highlights() }))
      fireEvent.click((await card()).getByRole('button', { name: /ここを起点にする.*VM の構成変更.*vm-change.*12:10:00/ }))
      await answer(1)
      expect(harness.calls[1].body.anchor).toBe('2026-03-22T00:10:00.000Z')
    })

    it.each(['vm-20', null])('変更の対象と vCenter で絞る（moid %s）', async (entity_moid) => {
      setup()
      renderTimeline()
      await answer(0, populated({ highlights: highlights({ config_changes: [{ ...CONFIG_CHANGE, entity_moid }] }) }))
      fireEvent.click((await card()).getByRole('button', { name: /この対象で絞る.*VM の構成変更.*vm-change/ }))
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ entity: 'vm-change', vcenter_id: VC })
      if (entity_moid) expect(harness.calls[1].body.entity_moid).toBe(entity_moid)
      else expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
    })

    it('終了時刻と対象が同じ変更のボタンを開始時刻と利用者で区別できる', async () => {
      setup()
      renderTimeline()
      const changes = [
        CONFIG_CHANGE,
        { ...CONFIG_CHANGE, first_utc: '2026-03-22T00:09:00Z', user_names: ['operator-c'], event_ids: [1] },
      ]
      await answer(0, populated({ highlights: highlights({ config_changes: changes }) }))
      const content = await card()
      for (const action of ['ここを起点にする', 'この対象で絞る', '一覧の']) {
        expect(content.getByRole('button', { name: new RegExp(`^${action}.*operator-a.*12:08:00.*12:10:00`) })).toBeInTheDocument()
        expect(content.getByRole('button', { name: new RegExp(`^${action}.*operator-c.*12:09:00.*12:10:00`) })).toBeInTheDocument()
      }
    })

    it('vCenter が無い変更は対象名で絞り、moid だけの変更には絞り込みを出さない', async () => {
      setup()
      renderTimeline()
      const changes = [
        { ...CONFIG_CHANGE, vcenter_id: null, vcenter_name: null },
        { ...CONFIG_CHANGE, vcenter_id: null, vcenter_name: null, entity_name: null, event_ids: [1] },
      ]
      await answer(0, populated({ highlights: highlights({ config_changes: changes }) }))
      const content = await card()
      expect(content.getByText('vm-20・3 件')).toBeInTheDocument()
      const filter = content.getByRole('button', { name: /この対象で絞る.*vm-change/ })
      expect(content.getAllByRole('button', { name: /^この対象で絞る/ })).toHaveLength(1)
      fireEvent.click(filter)
      await answer(1)
      expect(harness.calls[1].body.entity).toBe('vm-change')
      expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
      expect(harness.calls[1].body).not.toHaveProperty('vcenter_id')
    })

    it('変更に対応する行が 1 行なら、先頭の ID が違うまとめた行も開く', async () => {
      setup()
      renderTimeline()
      const response = populated()
      const merged = {
        ...response.items[0], entity_name: 'vm-change', ref: { entity_moid: 'vm-20' }, config_change_kind: CONFIG_CHANGE.kind,
      }
      await answer(0, populated({
        items: [merged, ...response.items.slice(1)],
        highlights: highlights({ config_changes: [{ ...CONFIG_CHANGE, event_ids: [99] }] }),
      }))
      fireEvent.click((await card()).getByRole('button', { name: /一覧の行へ移動.*VM の構成変更.*vm-change/ }))
      expect(await rowButton(/VmPoweredOffEvent/)).toHaveAttribute('aria-expanded', 'true')
      expect(await rowButton(/UserLoginSessionEvent/)).toHaveAttribute('aria-expanded', 'false')
    })

    it('対象も掲載行も無い変更には該当する操作を表示せず、同じ時刻は一度だけ表示する', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ highlights: highlights({ config_changes: [{
        ...CONFIG_CHANGE, first_utc: CONFIG_CHANGE.last_utc, entity_moid: null, entity_name: null, event_ids: [99],
      }] }) }))
      const content = await card()
      expect(content.queryByRole('button', { name: /この対象で絞る/ })).not.toBeInTheDocument()
      expect(content.queryByRole('button', { name: /一覧の行へ移動/ })).not.toBeInTheDocument()
      expect(content.getByText(/12:10:00/)).not.toHaveTextContent('～')
    })

    it('構成変更の行のバッジを表示し、一覧の上限を注記する', async () => {
      const items = populated().items
      setup()
      renderTimeline()
      await answer(0, populated({
        items: [{ ...items[0], config_change_kind: 'vm_reconfigure' }, ...items.slice(1)],
        total_items: 2,
        config_change_items_total: 3,
        config_change_items_shown: 1,
        config_change_items_truncated: true,
      }))
      const marked = await rowButton(/VmPoweredOffEvent/)
      expect(within(marked).getByText('構成変更')).toBeVisible()
      expect(marked).toHaveAccessibleName(/構成変更/)
      expect(await rowButton(/UserLoginSessionEvent/)).not.toHaveAccessibleName(/構成変更/)
      expect(screen.queryByRole('button', { name: '詳しく' })).not.toBeInTheDocument()
      const notices = within(screen.getByRole('region', { name: '表示結果の注記' }))
      expect(notices.getByRole('note')).toHaveTextContent('構成変更の行は、期間の終わりに近い 1 件だけを一覧に出しています')
      const markerNotes = screen.getByRole('region', { name: '重要な出来事と構成変更' })
      expect(markerNotes).toHaveTextContent('構成変更は期間の終わりに近い 1 件だけです')
      expect(markerNotes).not.toHaveTextContent('マーカーもその分だけです')
    })

    it('通常枠と構成変更枠の両方が上限を超えた場合は、別々の件数で注記を出す', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({
        anchor_utc: CONFIG_CHANGE.last_utc,
        truncated: true,
        total_items: 500,
        config_change_items_total: 3,
        config_change_items_shown: 1,
        config_change_items_truncated: true,
      }))
      const toggle = screen.getByRole('button', { name: '詳しく' })
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(screen.getByText('一部表示・構成変更の上限（2 件）')).toBeVisible()
      expect(screen.queryByRole('region', { name: '表示結果の注記' })).not.toBeInTheDocument()
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-expanded', 'true')
      const region = screen.getByRole('region', { name: '表示結果の注記' })
      expect(toggle).toHaveAttribute('aria-controls', region.id)
      const notices = within(region)
      const notes = notices.getAllByRole('note')
      expect(notes).toHaveLength(2)
      expect(notes[0]).toHaveTextContent('500 件中 2 件を表示しています。期間や対象を絞ってください')
      expect(notes[1]).toHaveTextContent('構成変更の行は、起点に近い 1 件だけを一覧に出しています')
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(region).not.toBeVisible()
      const markerNotes = screen.getByRole('region', { name: '重要な出来事と構成変更' })
      expect(within(markerNotes).getByText('出来事の一覧は起点の近くの 2 件だけを表示しているため、マーカーもその分だけです')).toBeInTheDocument()
      expect(within(markerNotes).getByText('構成変更は起点に近い 1 件だけです')).toBeInTheDocument()
    })
  })

  it('「イベント」「ログで開く」は行の時刻の前後 5 分と vCenter を渡すリンク', async () => {
    setup()
    renderTimeline()
    await answer(0)
    await openFirstRow()
    for (const [name, tab] of [
      ['イベント', 'events'],
      ['ログで開く', 'logs'],
    ] as const) {
      const href = screen.getByRole('link', { name }).getAttribute('href')!
      expect(href.startsWith(`#/${tab}?`)).toBe(true)
      const params = new URLSearchParams(href.split('?')[1])
      expect(params.get('vcenter_id')).toBe(VC)
      expect(params.get('from')).toBe('2026-03-22T00:05:00.000Z')
      // まとめた行（×3、最後は 00:14）は、最初の 5 分前から最後の 5 分後まで
      expect(params.get('to')).toBe('2026-03-22T00:19:00.000Z')
    }
  })

  it('「グラフ」は行の時刻の前後 30 分（まとめた行は end_utc の 30 分後まで）と vCenter と起点の目印を渡す', async () => {
    const onOpen = vi.fn()
    setup()
    renderTimeline({ onOpenInMetrics: onOpen })
    await answer(0)
    await openFirstRow()
    const region = screen.getByRole('region', { name: /VmPoweredOffEvent の詳細/ })
    fireEvent.click(within(region).getByRole('button', { name: 'グラフ' }))
    expect(onOpen).toHaveBeenLastCalledWith({
      from: '2026-03-21T23:40:00.000Z',
      to: '2026-03-22T00:44:00.000Z',
      vcenterId: VC,
      markerUtc: '2026-03-22T00:10:00.000Z',
      chartEventType: 'VmPoweredOffEvent',
    })
    // 単発の行
    fireEvent.click(await rowButton(/UserLoginSessionEvent/))
    const single = screen.getByRole('region', { name: /UserLoginSessionEvent の詳細/ })
    fireEvent.click(within(single).getByRole('button', { name: 'グラフ' }))
    expect(onOpen).toHaveBeenLastCalledWith({
      from: '2026-03-22T00:20:00.000Z',
      to: '2026-03-22T01:20:00.000Z',
      vcenterId: VC,
      markerUtc: '2026-03-22T00:50:00.000Z',
      chartEventType: 'UserLoginSessionEvent',
    })
  })

  it('vCenter の無い行と、開く先が無いときには「グラフ」を出さない', async () => {
    const onOpen = vi.fn()
    setup()
    const { unmount } = renderTimeline({ onOpenInMetrics: onOpen })
    await answer(0)
    fireEvent.click(await rowButton(/CPU 高負荷: 発火/))
    const region = screen.getByRole('region', { name: /CPU 高負荷: 発火 の詳細/ })
    expect(within(region).queryByRole('button', { name: 'グラフ' })).not.toBeInTheDocument()
    unmount()
    setup()
    renderTimeline()
    await answer(0)
    await openFirstRow()
    const first = screen.getByRole('region', { name: /VmPoweredOffEvent の詳細/ })
    expect(within(first).queryByRole('button', { name: 'グラフ' })).not.toBeInTheDocument()
  })

  it('最初の兆候をクリックすると該当行が開いて強調される。影響の大きい対象のクリックで対象を絞る', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const highlights = await screen.findByRole('region', { name: '期間全体の手掛かり' }).catch(() => screen.getByLabelText('期間全体の手掛かり'))
    fireEvent.click(within(highlights).getByRole('button', { name: /^一覧の行へ移動.*VmPoweredOffEvent/ }))
    const row = (await rowButton(/VmPoweredOffEvent/)).closest('li')!
    expect(row).toHaveClass('timeline-row--revealed')
    openClueComparison()
    const fresh = screen.getByRole('heading', { name: '初めて出たイベント種別' }).parentElement!
    expect(fresh).toHaveTextContent('VmPoweredOffEvent 3 件・最大スコア 55・最初')
    fireEvent.click(screen.getByRole('tab', { name: /^検知と変更/ }))
    fireEvent.click(within(screen.getByRole('region', { name: '期間全体の手掛かり' })).getByRole('button', { name: 'vm-a' }))
    loadDraft()
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC, entity_moid: 'vm-10' })
    expect(window.location.hash).toContain('entity_moid=vm-10')
  })

  it.each([true, false])('一覧に行がない最初の兆候は移動できず、上限の注記は打ち切り時だけ出す（truncated=%s）', async (truncated) => {
    setup()
    renderTimeline()
    await answer(
      0,
      populated({
        truncated,
        highlights: {
          first_signal: { ...VIEW_RESPONSE_EXAMPLE.items[1], id: 'alert:99', title: '切り捨てられた警告' },
          top_entities: [],
          new_event_types: [],
        },
      }),
    )
    const first = within(screen.getByRole('heading', { name: '最初の兆候' }).parentElement!)
    expect(first.getByText('切り捨てられた警告')).toBeVisible()
    expect(first.queryByRole('button', { name: /^一覧の/ })).not.toBeInTheDocument()
    expect(Boolean(first.queryByText(/表示件数の上限により一覧に含まれていません/))).toBe(truncated)
    expect(screen.queryByText('影響の大きい対象')).not.toBeInTheDocument()
  })

  it('件数の推移グラフ: キーボードで棒を選んで Enter で期間をその範囲に絞り、「絞り込み前の期間に戻す」で戻せる', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
    chart.focus()
    fireEvent.keyDown(chart, { key: 'ArrowRight' }) // 先頭の棒
    fireEvent.keyDown(chart, { key: 'ArrowRight' }) // 2 本目: 00:20〜00:40
    expect(chart.querySelector('.timeline-overview__announce')).toHaveTextContent('2 件')
    fireEvent.keyDown(chart, { key: 'Enter' })
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ from: '2026-03-22T00:20:00.000Z', to: '2026-03-22T00:40:00.000Z' })
    expect(window.location.hash).toContain('from=2026-03-22T00%3A20%3A00.000Z')
    fireEvent.click(screen.getByRole('button', { name: '絞り込み前の期間に戻す' }))
    await answer(2)
    expect(harness.calls[2].body.from).not.toBe('2026-03-22T00:20:00.000Z')
    expect(window.location.hash).toBe('#/timeline?range=1h')
    expect(screen.queryByRole('button', { name: '絞り込み前の期間に戻す' })).not.toBeInTheDocument()
  })

  it('件数の推移グラフ: Shift + 矢印で範囲を広げられる。最後の棒は期間の終わりで切る', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ to_utc: '2026-03-22T00:50:00Z' }))
    const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
    fireEvent.keyDown(chart, { key: 'Home' })
    fireEvent.keyDown(chart, { key: 'ArrowRight', shiftKey: true })
    fireEvent.keyDown(chart, { key: 'ArrowRight', shiftKey: true })
    fireEvent.keyDown(chart, { key: 'Enter' })
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:50:00.000Z' })
  })

  it('起点があれば件数の推移グラフに縦線（ラベル「起点」）が出る', async () => {
    window.history.replaceState(null, '', '/#/timeline?range=1h&anchor=2026-03-22T00:30:00.000Z')
    setup()
    renderTimeline()
    await answer(0, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))
    await screen.findByRole('application', { name: /件数の推移グラフ/ })
    const line = document.querySelector('.recharts-reference-line line')!
    // 起点（00:30）は 2 本目の棒（00:20〜00:40）。3 本の棒が 3 等分する描画領域の真ん中あたりに引く
    const x = Number(line.getAttribute('x1'))
    const bars = [...document.querySelectorAll('.recharts-bar-rectangle')].map((el) => el.getBoundingClientRect())
    expect(bars.length).toBeGreaterThan(0)
    expect(x).toBeGreaterThan(32 + (640 - 32 - 8) / 3)
    expect(x).toBeLessThan(32 + (2 * (640 - 32 - 8)) / 3)
  })

  it('truncated のときは「N 件中 M 件を表示しています。期間や対象を絞ってください」を上部に出す', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ truncated: true, total_items: 1500 }))
    expect(await screen.findByRole('note')).toHaveTextContent('1500 件中 3 件を表示しています。期間や対象を絞ってください')
  })

  it.each([
    [false, false], [true, false], [false, true], [true, true],
  ])('通常の表示件数と追加した構成変更の行数を案内する（通常枠の打ち切り=%s、構成変更枠=%s）', async (truncated, configTruncated) => {
    setup()
    renderTimeline()
    const base = populated()
    await answer(0, {
      ...base,
      items: [...base.items, configItem],
      total_items: truncated ? 500 : 3,
      truncated,
      config_change_items_total: configTruncated ? 2 : 1,
      config_change_items_shown: 1,
      config_change_items_truncated: configTruncated,
    })

    expect(await rowButton(/構成を変更したイベント/)).toBeVisible()
    expect(itemFilterButton('すべて（4）')).toHaveAttribute('aria-pressed', 'true')
    expect(itemFilterButton('構成変更（1）')).toBeVisible()
    expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent(
      `${truncated ? '500 件中 ' : ''}3 件の出来事を表示しています（ほかに構成変更 1 行を一覧に足しています）。`,
    )
    if (truncated || configTruncated) {
      expect(itemFilterGroup()).toHaveAccessibleDescription('（一部の行だけ）')
      expect(screen.getByText('（一部の行だけ）')).toBeVisible()
    } else {
      expect(itemFilterGroup()).not.toHaveAccessibleDescription()
    }
    if (truncated) {
      if (configTruncated) fireEvent.click(screen.getByRole('button', { name: '詳しく' }))
      expect(screen.getByText(/^500 件中 3 件を表示しています。/)).toBeVisible()
      expect(screen.getByRole('region', { name: '重要な出来事と構成変更' })).toHaveTextContent(
        '出来事の一覧は起点が無いときの優先順（重大度の高い順など）で選んだ 3 件だけを表示しているため、マーカーもその分だけです',
      )
    }
  })

  it('一覧の打ち切りと取得できていない種別をボタンの横に併記する', async () => {
    setup()
    renderTimeline()
    await answer(0, populated({ truncated: true, total_items: 500, omitted_sources: [{ source: 'log', reason: 'limit' }] }))
    expect(itemFilterGroup()).toHaveAccessibleDescription('（一部の行だけ） （ログは不明）')
  })

  it('期間内に出来事が無いときは空の状態と「期間を広げる」を出し、押すと期間が広がる', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    expect(await screen.findByText('この期間に出来事はありません。')).toBeInTheDocument()
    fireEvent.click(within(screen.getByRole('region', { name: '出来事の一覧' })).getByRole('button', { name: '期間を広げる' }))
    await answer(1, emptyViewResponse())
    const span = (i: number) => Date.parse(String(harness.calls[i].body.to)) - Date.parse(String(harness.calls[i].body.from))
    expect(span(1)).toBe(span(0) * 6) // 1 時間 → 6 時間のプリセット
  })

  it('422 はサーバの detail をそのまま表示する', async () => {
    setup()
    renderTimeline()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: 'イベントの種類が多すぎて集計できません。' }, 422))
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('イベントの種類が多すぎて集計できません。')
  })

  it('422（件数が多すぎる）は、読み直しても同じ結果なので「再読み込み」を出さない。サーバの文言はそのまま出す', async () => {
    setup()
    renderTimeline()
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(0))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: '対象の出来事が多すぎて集計できません。期間を短くしてください。' }, 422))
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('対象の出来事が多すぎて集計できません。期間を短くしてください。')
    expect(screen.queryByRole('button', { name: '再読み込み' })).not.toBeInTheDocument()
  })

  it('混み合い（503 が続く）は「混み合っています」と分かる表示にする', async () => {
    setup()
    renderTimeline()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({}, 503, { 'Retry-After': '1' }))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100)
    })
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    await act(async () => {
      harness.calls[1].resolve(jsonResponse({}, 503))
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('混み合っています')
    // 読み直す意味があるエラーには、今までどおり「再読み込み」を出す
    expect(screen.getByRole('button', { name: '再読み込み' })).toBeInTheDocument()
  })

  it('URL の条件（固定の期間・対象・vCenter）を復元して表示する', async () => {
    window.history.replaceState(
      null,
      '',
      `/#/timeline?from=2026-03-20T00:00:00.000Z&to=2026-03-20T06:00:00.000Z&entity=esx01&vcenter_id=${VC}`,
    )
    setup({ vcenters: [{ id: VC, name: 'vc-main', host: 'h', port: 443, username: 'u', is_enabled: true, created_at: '2026-01-01T00:00:00Z' }] })
    renderTimeline()
    await answer(0, emptyViewResponse())
    expect(screen.getByLabelText('対象（ホスト・VM 名）')).toHaveValue('esx01')
    await waitFor(() => expect(screen.getByLabelText('vCenter')).toHaveValue(VC))
    expect(harness.calls[0].body).toMatchObject({ from: '2026-03-20T00:00:00.000Z', to: '2026-03-20T06:00:00.000Z', entity: 'esx01' })
    expect(screen.getByRole('button', { name: '直近 6 時間' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: '直近 6 時間' })).toHaveClass('btn--gray')
  })

  it('種別（イベント / アラート）を切り替えると sources が変わる。最小スコアは詳細設定に畳まれる', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByLabelText('イベント'))
    loadDraft()
    await answer(1, emptyViewResponse())
    expect(harness.calls[1].body.sources).toEqual(['alert', 'metric', 'log'])
    for (const name of ['アラート', 'メトリクス', 'ログ']) fireEvent.click(screen.getByLabelText(name))
    // 下書きの間も、最後の 1 つは外せない。
    expect(screen.getByLabelText('ログ')).toBeDisabled()
    loadDraft()
    await answer(2, emptyViewResponse())
    expect(harness.calls[2].body.sources).toEqual(['log'])
    expect(screen.getByLabelText('ログ')).toBeDisabled() // 最後の 1 つは外せない
    const details = screen.getByText('詳細設定').closest('details')!
    expect(details).not.toHaveAttribute('open')
    const score = within(details).getByLabelText('最小スコア')
    fireEvent.change(score, { target: { value: '40' } })
    fireEvent.blur(score)
    loadDraft()
    await answer(3, emptyViewResponse())
    expect(harness.calls[3].body.min_score).toBe(40)
  })

  it('詳細設定で構成変更は最小スコアに関係なく表示することを案内する', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByText('詳細設定'))
    expect(screen.getByText(/構成変更は最小スコアに関係なく表示します。/)).toBeVisible()
  })

  it('「この範囲をチャットで分析」は開く先があるときだけ出し、押すと読み込んだ期間と vCenter だけを渡す', async () => {
    setup()
    const { unmount } = renderTimeline()
    await answer(0, populated())
    await screen.findByRole('list', { name: '出来事の一覧' })
    expect(screen.queryByRole('button', { name: 'この範囲をチャットで分析' })).not.toBeInTheDocument()
    unmount()

    const onOpen = vi.fn()
    setup()
    renderTimeline({ onOpenInChat: onOpen })
    await answer(0, populated())
    const records = within(screen.getByRole('region', { name: '調査の保存と共有' }))
    expect(records.getByRole('group', { name: '調査資料を出力' })).toBeVisible()
    expect(records.getByRole('button', { name: 'スナップショット' })).toHaveAttribute('aria-expanded', 'false')
    fireEvent.change(await screen.findByLabelText('対象（ホスト・VM 名）'), { target: { value: 'vm-a' } })
    loadDraft()
    await answer(1, populated())
    const button = screen.getByRole('button', { name: 'この範囲をチャットで分析' })
    // 対象の絞り込みは渡らないことを、操作の説明に書く
    expect(button).toHaveAttribute('title', expect.stringContaining('対象'))
    await waitFor(() => expect(button).toBeEnabled())
    fireEvent.click(button)
    expect(onOpen).toHaveBeenCalledTimes(1)
    const focus = onOpen.mock.calls[0][0] as Record<string, unknown>
    expect(Object.keys(focus).sort()).toEqual(['from', 'fromSavedSnapshot', 'narrowedBy', 'to', 'vcenterId'])
    expect(focus.vcenterId).toBeNull()
    // 絞っていた対象は渡さず、絞っていたことだけ知らせる
    expect(focus.narrowedBy).toEqual(['対象'])
    expect(focus.fromSavedSnapshot).toBe(false)
    expect(Date.parse(String(focus.to))).toBeGreaterThan(Date.parse(String(focus.from)))
  })

  it('名前が空でも moid で絞っているとチャットへの引き継ぎに「対象」と出す', async () => {
    setup()
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity_moid=vm-10`)
    const onOpen = vi.fn()
    renderTimeline({ onOpenInChat: onOpen })
    await answer(0)
    fireEvent.click(screen.getByRole('button', { name: 'この範囲をチャットで分析' }))
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ narrowedBy: ['対象'] }))
  })

  it('operator にも結果の読み込み中と失敗後は理由付きのチャットボタンを出す', async () => {
    setup()
    const onOpenInChat = vi.fn()
    renderTimeline({ onOpenInChat })
    const expectPendingChat = () => {
      const button = screen.getByRole('button', { name: 'この範囲をチャットで分析' })
      expect(button).toBeVisible()
      expect(button).toBeDisabled()
      expect(button.parentElement).toHaveTextContent('結果を読み込むと使えます。')
      expect(button).toHaveAccessibleDescription('結果を読み込むと使えます。')
      fireEvent.click(button)
    }
    expectPendingChat()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => harness.calls[0].resolve(jsonResponse({ detail: '失敗しました' }, 500)))
    await screen.findByRole('alert')
    expectPendingChat()
    expect(screen.getByText('手掛かりを読み込めなかったため、候補を出せません。')).toBeVisible()
    expect(onOpenInChat).not.toHaveBeenCalled()
  })

  it('チャットへ渡す vCenter と絞り込みの注記は、表示中の結果の要求から取る', async () => {
    const onOpen = vi.fn()
    setup({ vcenters: [{ id: VC, name: 'vc-main' }] })
    renderTimeline({ onOpenInChat: onOpen })
    await answer(0, populated())
    await screen.findByRole('list', { name: '出来事の一覧' })
    fireEvent.change(screen.getByLabelText('vCenter'), { target: { value: VC } })
    fireEvent.change(screen.getByLabelText('対象（ホスト・VM 名）'), { target: { value: 'vm-a' } })
    loadDraft()
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(1))
    fireEvent.click(screen.getByRole('button', { name: 'この範囲をチャットで分析' }))
    expect(onOpen.mock.calls[0][0]).toMatchObject({ vcenterId: null, narrowedBy: [] })
  })

  it('スナップショットは既定で閉じており、開くと一覧を読み、選ぶと期間と vCenter が条件へ入って読み直す', async () => {
    const onOpen = vi.fn()
    setup({
      snapshots: [
        {
          snapshot_id: 's1',
          from: '2026-03-10T00:00:00Z',
          to: '2026-03-10T03:00:00Z',
          operator_note: '一次調査メモ',
          timestamp_utc: '2026-03-10T03:30:00Z',
          build_request_payload: { from: '2026-03-10T00:00:00Z', to: '2026-03-10T03:00:00Z', vcenter_id: VC },
          graph_context: { vcenter_id: VC },
        },
      ],
    })
    renderTimeline({ onOpenSnapshotInMetrics: onOpen })
    await answer(0, emptyViewResponse())
    const fetchCalls = () => (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => String(c[0]))
    expect(fetchCalls().some((u) => u.includes('/snapshots/manual'))).toBe(false)
    const toggle = screen.getByRole('button', { name: /スナップショット/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('button', { name: '一次調査メモ' })).not.toBeInTheDocument()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const item = await screen.findByRole('button', { name: '一次調査メモ' })
    // 開いただけでは条件を上書きしない（先頭を自動で選ばない）
    expect(harness.calls).toHaveLength(1)
    fireEvent.click(item)
    await answer(1, emptyViewResponse())
    expect(harness.calls[1].body).toMatchObject({
      from: '2026-03-10T00:00:00.000Z',
      to: '2026-03-10T03:00:00.000Z',
      vcenter_id: VC,
    })
    expect(window.location.hash).toContain('from=2026-03-10T00%3A00%3A00.000Z')
    fireEvent.click(screen.getByRole('button', { name: 'グラフ' }))
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ snapshot_id: 's1' }))
  })

  it('スナップショットの保存は、表示中の条件を view_request として送り（結果は送らず）、運用メモが必須', async () => {
    let saved: Record<string, unknown> | null = null
    setupAlarmClues()
    harness.extra.set('/api/incident-timeline/snapshots/manual', (_url, init) => {
      saved = JSON.parse(String(init?.body)) as Record<string, unknown>
      return jsonResponse(
        {
          snapshot_id: '00000000-0000-0000-0000-000000000001',
          operator_note: String(saved.operator_note),
          timestamp_utc: '2026-03-22T01:23:45Z',
          build_request_payload: { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z' },
        },
        201,
      )
    })
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByLabelText('ログ'))
    loadDraft()
    await answer(1, populated())
    fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
    await screen.findByRole('region', { name: 'アラームの手掛かり' })
    fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
    const save = await screen.findByRole('button', { name: 'スナップショットを保存' })
    await waitFor(() => expect(save).toBeDisabled())
    fireEvent.change(screen.getByLabelText('運用メモ（必須）'), { target: { value: '保存テスト' } })
    await waitFor(() => expect(save).toBeEnabled())
    fireEvent.click(save)
    await waitFor(() => expect(saved).not.toBeNull())
    expect(saved).toMatchObject({ operator_note: '保存テスト' })
    expect(saved).toHaveProperty('build_request_payload')
    // 表示中の条件（種別から外したログも含む）をそのまま送る。結果は送らない
    expect(saved!.view_request).toEqual(harness.calls[1].body)
    expect((saved!.view_request as { sources: string[] }).sources).toEqual(['event', 'alert', 'metric'])
    expect(saved!.from).toBe(harness.calls[1].body.from)
    expect(saved).not.toHaveProperty('items')
    expect(saved).not.toHaveProperty('result')
    expect(saved).not.toHaveProperty('result_payload')
  })

  describe('結果つきのスナップショット', () => {
    const SNAPSHOT_ID = '00000000-0000-4000-8000-0000000000aa'
    const viewRequest = {
      from: '2026-03-10T00:00:00Z',
      to: '2026-03-10T03:00:00Z',
      vcenter_id: VC,
      entity: 'esx01',
      anchor: null,
      min_score: 40,
      sources: ['event', 'alert'],
      metric_threshold_cpu_pct: 90,
      metric_threshold_memory_pct: 88,
      metric_threshold_disk_pct: 75,
      metric_threshold_network_pct: 75,
      item_limit: 500,
    }
    const listItem = (overrides: Record<string, unknown> = {}) => ({
      snapshot_id: SNAPSHOT_ID,
      from: '2026-03-10T00:00:00Z',
      to: '2026-03-10T03:00:00Z',
      operator_note: '結果つきメモ',
      timestamp_utc: '2026-03-10T03:30:00Z',
      build_request_payload: { from: '2026-03-10T00:00:00Z', to: '2026-03-10T03:00:00Z', vcenter_id: VC },
      has_result: true,
      view_request: viewRequest,
      ...overrides,
    })
    const detailOf = (overrides: Record<string, unknown> = {}) => ({
      ...listItem(),
      result: populated({ from_utc: '2026-03-10T00:00:00Z', to_utc: '2026-03-10T03:00:00Z' }),
      ...overrides,
    })
    const openSnapshot = async (item: unknown, detail: unknown, mocks: {
      impact?: (url: string) => Response
      configDiffs?: (url: string) => Response
      topVms?: (url: string) => Response
      exportSnapshot?: (url: string) => Response
    } = {}) => {
      setup({ snapshots: [item] })
      if (mocks.impact) harness.extra.set('/api/inventory/impact?', mocks.impact)
      if (mocks.configDiffs) harness.extra.set('/api/inventory/config-diffs?', mocks.configDiffs)
      if (mocks.topVms) harness.extra.set('/api/inventory/top-vms?', mocks.topVms)
      if (mocks.exportSnapshot) harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}/export?`, mocks.exportSnapshot)
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detail))
      const view = renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      return view
    }

    it('保存結果を表示している間は、固定されても調査の見出しを縮めない（Issue #546）', async () => {
      const original = globalThis.IntersectionObserver
      FakeIntersectionObserver.reset()
      vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
      try {
        await openSnapshot(listItem(), detailOf())
        await screen.findByRole('note', { name: '保存結果を表示中' })
        const header = screen.getByRole('region', { name: '調査の見出し' })
        fireIntersection(header.nextElementSibling!, { isIntersecting: false, top: -20 })
        expect(header).not.toHaveAttribute('data-condensed')
        expect(within(header).getByRole('button', { name: '調査の見出しの全体を表示' })).toHaveAttribute('aria-disabled', 'true')
      } finally {
        vi.stubGlobal('IntersectionObserver', original)
      }
    })

    it('縮めている間に読み込みの注記（snapshotBanner）へ焦点が移ると開き、焦点が見出しの外へ出てから縮め直す（Issue #546）', async () => {
      const original = globalThis.IntersectionObserver
      FakeIntersectionObserver.reset()
      vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
      try {
        setup({ snapshots: [listItem()] })
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf({ has_result: false, result: null })))
        renderTimeline()
        await answer(0, emptyViewResponse())
        const header = screen.getByRole('region', { name: '調査の見出し' })
        fireIntersection(header.nextElementSibling!, { isIntersecting: false, top: -20 })
        expect(header).toHaveAttribute('data-condensed')
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
        await answer(1, emptyViewResponse())
        // 注記は縮めて隠す「調査の状態の知らせ」の中にあり、TimelinePanel が焦点を移す。
        const note = await screen.findByRole('note', { name: '読み込みの注記' })
        await waitFor(() => expect(note).toHaveFocus())
        expect(note.closest('.timeline-investigation-header__notices')).not.toBeNull()
        expect(header).not.toHaveAttribute('data-condensed')
        // 見出しの外へ焦点が移ったら、次の描画で縮め直す。
        const outside = document.createElement('button')
        document.body.append(outside)
        try {
          act(() => outside.focus())
          await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
          await waitFor(() => expect(header).toHaveAttribute('data-condensed'))
        } finally {
          outside.remove()
        }
      } finally {
        vi.stubGlobal('IntersectionObserver', original)
      }
    })

    describe('スナップショットを開く頼みの入口（Issue #577 の PR F2b-1）', () => {
      const evidenceView = {
        snapshot_id: SNAPSHOT_ID, capture_status: 'complete', capture_error: null,
        fired_at: '2026-03-10T03:30:00Z', captured_at: '2026-03-10T03:35:00Z', has_material: true,
        lines: ['- 材料の状態: 材料とタイムラインを集めました。'], running_tasks: null, entity_states: null,
      }
      /** インシデントの「タイムラインで開く」（App の snapshotToOpen）を真似る親。 */
      const renderWithHandoff = () => {
        let openFromIncident: (id: string) => void = () => {}
        const register = (open: (id: string) => void) => { openFromIncident = open }
        function Host() {
          const [request, setRequest] = useState<{ id: string; nonce: number } | null>(null)
          useEffect(() => register((id) => setRequest((previous) => ({ id, nonce: (previous?.nonce ?? 0) + 1 }))), [])
          return <TimelinePanel onError={onError} snapshotToOpen={request} onSnapshotOpenRequested={() => setRequest(null)} />
        }
        render(<ThemeProvider><TimeZoneProvider><Host /></TimeZoneProvider></ThemeProvider>)
        return { openFromIncident: (id: string) => act(() => openFromIncident(id)) }
      }

      it('一覧の行から開いて閉じた後、インシデントから同じスナップショットを開くと、区画をまた出して知らせへフォーカスを移す', async () => {
        setup({ snapshots: [listItem({ capture_status: 'complete', evidence_saved: true })] })
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}/evidence?`, () => jsonResponse(evidenceView))
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf()))
        const { openFromIncident } = renderWithHandoff()
        await answer(0, emptyViewResponse())
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
        const region = await screen.findByRole('region', { name: /^発火時の材料/ })
        await within(region).findAllByRole('listitem')
        fireEvent.click(within(region).getByRole('button', { name: '閉じる' }))
        expect(screen.queryByRole('region', { name: /^発火時の材料/ })).toBeNull()
        await openFromIncident(SNAPSHOT_ID)
        const again = await screen.findByRole('region', { name: /^発火時の材料/ })
        await within(again).findAllByRole('listitem')
        const note = await screen.findByRole('note', { name: '保存結果を表示中' })
        await waitFor(() => expect(note).toHaveFocus())
      })

      describe('通知履歴から開く（PR F2b-2）', () => {
        const renderFromAlert = () => {
          const onBack = vi.fn()
          const element = (request: { id: string; nonce: number; alertId?: number } | null) => (
            <ThemeProvider><TimeZoneProvider>
              <TimelinePanel onError={onError} snapshotToOpen={request} onBackToAlertHistory={onBack} />
            </TimeZoneProvider></ThemeProvider>
          )
          const { rerender } = render(element(null))
          return { onBack, open: (nonce: number, alertId?: number) => act(() => rerender(element({ id: SNAPSHOT_ID, nonce, alertId }))) }
        }
        const region = () => screen.findByRole('region', { name: /^発火時の材料/ })

        it('保存結果の知らせが後から届いても、フォーカスは材料の見出しに残す。戻るで通知の行の ID を渡して閉じる', async () => {
          setup({ snapshots: [] })
          let finish: (response: Response) => void = () => {}
          harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}/evidence?`, () => jsonResponse(evidenceView))
          harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => new Promise<Response>((resolve) => { finish = resolve }))
          const { onBack, open } = renderFromAlert()
          await answer(0, emptyViewResponse())
          open(1, 42)
          const heading = within(await region()).getByRole('heading')
          expect(heading).toHaveFocus()
          await act(async () => { finish(jsonResponse(detailOf())) })
          expect(await screen.findByRole('note', { name: '保存結果を表示中' })).toBeInTheDocument()
          expect(heading).toHaveFocus()
          expect(screen.queryByRole('button', { name: '閉じる' })).toBeNull()

          fireEvent.click(screen.getByRole('button', { name: '通知履歴に戻る' }))
          expect(onBack).toHaveBeenCalledExactlyOnceWith(42)
          expect(screen.queryByRole('region', { name: /^発火時の材料/ })).toBeNull()
          // 開き直すとまた出る。インシデントから開き直したら「閉じる」になり、知らせへフォーカスを移す
          open(2, 42)
          expect(within(await region()).getByRole('heading')).toHaveFocus()
          open(3)
          await act(async () => { finish(jsonResponse(detailOf())) })
          expect(within(await region()).getByRole('button', { name: '閉じる' })).toBeInTheDocument()
          await waitFor(() => expect(screen.getByRole('note', { name: '保存結果を表示中' })).toHaveFocus())
        })

        it('スナップショットの詳細を読めなくても、区画と戻る操作とフォーカスを残し、もう無いことを書く', async () => {
          setup({ snapshots: [] })
          const missing = () => jsonResponse({ detail: 'missing' }, 404)
          harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}/evidence?`, missing)
          harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, missing)
          const { onBack, open } = renderFromAlert()
          await answer(0, emptyViewResponse())
          open(1, 42)
          await waitFor(() => expect(onError).toHaveBeenCalledWith('スナップショットを開けませんでした'))
          const evidence = await region()
          expect(await within(evidence).findByText(/^このスナップショットはもうありません/)).toBeVisible()
          expect(within(evidence).getByRole('heading')).toHaveFocus()
          fireEvent.click(within(evidence).getByRole('button', { name: '通知履歴に戻る' }))
          expect(onBack).toHaveBeenCalledExactlyOnceWith(42)
        })
      })

      it('一覧の行から開くたびに、知らせの文が前と同じでも、知らせへフォーカスを移す', async () => {
        setup({ snapshots: [listItem()] })
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf({ has_result: false, result: null })))
        renderTimeline()
        await answer(0, emptyViewResponse())
        const toggle = screen.getByRole('button', { name: /スナップショット/ })
        fireEvent.click(toggle)
        const row = await screen.findByRole('button', { name: '結果つきメモ' })
        fireEvent.click(row)
        await answer(1, emptyViewResponse())
        const note = await screen.findByRole('note', { name: '読み込みの注記' })
        await waitFor(() => expect(note).toHaveFocus())
        // ほかへ移ってから同じ行を押し直す（知らせの文は同じ）
        act(() => row.focus())
        fireEvent.click(row)
        await waitFor(() => expect(screen.getByRole('note', { name: '読み込みの注記' })).toHaveFocus())
      })
    })

    it('保存結果は知らせだけを強調し、操作で外したあと同じ保存結果を開き直すと強調し直す', async () => {
      await openSnapshot(listItem(), detailOf())
      const note = await screen.findByRole('note', { name: '保存結果を表示中' })
      const frame = note.parentElement!
      expect(frame).toHaveAttribute('data-entry-emphasis', 'true')
      expect(document.querySelectorAll('[data-entry-emphasis]')).toHaveLength(1)
      await waitFor(() => expect(note).toHaveFocus())
      expect(frame).toHaveAttribute('data-entry-emphasis', 'true')
      const details = screen.getByRole('button', { name: '保存結果の詳細' })
      for (const expanded of ['true', 'false']) {
        fireEvent.click(details)
        expect(details).toHaveAttribute('aria-expanded', expanded)
        expect(frame).toHaveAttribute('data-entry-emphasis', 'true')
      }
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: /^2 手掛かりを見つける/ }))
      expect(frame).not.toHaveAttribute('data-entry-emphasis')
      fireEvent.click(screen.getByRole('button', { name: '結果つきメモ' }))
      await waitFor(() => expect(frame).toHaveAttribute('data-entry-emphasis', 'true'))
    })

    it.each([
      ['出力', false], ['インシデントに追加', false],
      ['出力', true], ['インシデントに追加', true],
    ] as const)('表示中のスナップショットを%sしたときの段 4（再集計で先に切り替える: %s）', async (action, reaggregate) => {
      let respond!: (value: Response) => void
      const pending = new Promise<Response>((resolve) => { respond = resolve })
      const requested = vi.fn(() => pending as unknown as Response)
      await openSnapshot(listItem(), detailOf(), { exportSnapshot: requested })
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const row = within(screen.getByRole('button', { name: '結果つきメモ' }).closest('li')!)
      const step = () => within(investigationSteps()).getByRole('button', { name: /^4 記録して共有/ })
      let completed: () => Promise<unknown>
      let response: Response
      if (action === '出力') {
        vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:snapshot')
        vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
        const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
        fireEvent.click(row.getByRole('button', { name: /Markdown で出力/ }))
        completed = () => waitFor(() => expect(download).toHaveBeenCalled())
        response = new Response('# 調査資料')
      } else {
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/snapshots`, requested)
        harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
        fireEvent.click(row.getByRole('button', { name: 'インシデントに追加' }))
        const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
        await dialog.findByRole('option', { name: INCIDENT_TITLE })
        fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
        fireEvent.click(dialog.getByRole('button', { name: '追加' }))
        completed = () => waitFor(() => expect(dialog.getByRole('status')).toHaveTextContent(/追加しました/))
        response = jsonResponse({ added: 1, results: [{ id: SNAPSHOT_ID, result: 'added', link_id: 1 }] })
      }
      await waitFor(() => expect(requested).toHaveBeenCalledOnce())
      expect(step()).not.toHaveTextContent('（済み）')
      if (reaggregate) {
        // 調査の跡が無いので、再集計しても世代を保つ。
        fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
        await answer(1)
      }
      await act(async () => respond(response))
      await completed()
      if (reaggregate) expect(step()).not.toHaveTextContent('（済み）')
      else expect(step()).toHaveTextContent('（済み）')
      if (action === 'インシデントに追加') {
        expect(await screen.findByRole('list', { name: 'この画面から追加した証跡' })).toHaveTextContent('結果つきメモ')
      }
    })

    it('段 3 を見ている間に保存結果を開き、別の保存結果に替えて列が動いても、ページの位置は合わせ直さない', async () => {
      const originalWidth = window.innerWidth
      vi.stubGlobal('ResizeObserver', class {
        observe() {}
        disconnect() {}
      })
      try {
        setViewportWidth(1280)
        const other = listItem({ snapshot_id: '00000000-0000-4000-8000-0000000000bb', operator_note: '別の保存結果' })
        setup({ snapshots: [listItem(), other] })
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf()))
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${other.snapshot_id}`, () => jsonResponse({ ...other, result: populated() }))
        renderTimeline()
        await answer(0)
        vi.spyOn(investigationHeader(), 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, 170))
        const column = pageScrollTarget(screen.getByRole('heading', { name: '出来事の一覧', exact: true }))
        let columnTop = 216
        vi.spyOn(column, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, columnTop, 450, 360))
        fireEvent.click(within(investigationSteps()).getByRole('button', { name: '3 出来事で確かめる' }))
        const scrollPage = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        columnTop += 290
        fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
        await screen.findByRole('note', { name: '保存結果を表示中' })
        expect(column.isConnected).toBe(true)
        expect(scrollPage).not.toHaveBeenCalled()
        // 別の保存結果に替えても、要求した条件の鍵はどちらも無いので戻さない。
        columnTop += 290
        fireEvent.click(screen.getByRole('button', { name: '別の保存結果' }))
        await waitFor(() => expect(savedDetails()).toHaveTextContent('運用メモ: 別の保存結果'))
        expect(column.isConnected).toBe(true)
        expect(scrollPage).not.toHaveBeenCalled()
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    const savedDetailsToggle = () => within(investigationHeader()).getByRole('button', { name: '保存結果の詳細' })
    const savedDetails = () => document.getElementById(savedDetailsToggle().getAttribute('aria-controls')!)!

    it('保存結果の要約にフォーカスし、全文は注記とは別に開閉する', async () => {
      await openSnapshot(listItem(), detailOf({
        result: populated({
          truncated: true,
          total_items: 500,
          omitted_sources: [{ source: 'log', reason: 'limit' }],
        }),
      }))
      const header = within(investigationHeader())
      const banner = await header.findByRole('note', { name: '保存結果を表示中' })
      const toggle = resultNotesToggle()
      const details = document.getElementById(toggle.getAttribute('aria-controls')!)!
      expect(details).not.toBeVisible()
      expect(details).not.toContainElement(banner)
      expect(banner).toBeVisible()
      expect(banner).toHaveFocus()
      expect(banner).toHaveTextContent(/保存結果を表示中（保存 .+）/)
      expect(banner).not.toHaveTextContent(/運用メモ|保持期間/)
      expect(header.getByRole('button', { name: '現在のデータで再集計' })).toBeVisible()
      const savedToggle = savedDetailsToggle()
      expect(savedToggle).toHaveAttribute('aria-expanded', 'false')
      expect(savedDetails()).not.toBeVisible()
      fireEvent.click(savedToggle)
      expect(savedToggle).toHaveAttribute('aria-expanded', 'true')
      expect(savedDetails()).toBeVisible()
      expect(details).not.toBeVisible()
      for (const text of ['保存した日時', '保存した期間', '運用メモ', '保持期間']) {
        expect(savedDetails()).toHaveTextContent(text)
      }
      fireEvent.click(savedToggle)
      expect(savedDetails()).not.toBeVisible()
    })

    it('保存した条件がログを含む moid だけなら、保存結果のログも未集計と分かる', async () => {
      const request = { ...viewRequest, entity: '', entity_moid: 'host-10', sources: ['event', 'log'] }
      await openSnapshot(listItem({ view_request: request }), detailOf({ view_request: request, result: emptyViewResponse() }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const overview = within(screen.getByRole('region', { name: '件数の推移' }))
      expect(overview.getByText('対象名が無いため、エラーログは集計していません。')).toBeVisible()
      expect(itemFilterGroup()).toHaveAccessibleDescription('（アラート・メトリクス・ログは不明）')
      expect(overview.queryByRole('application', { name: '件数の推移グラフ' })).not.toBeInTheDocument()
    })

    it('対象名があっても log_scope が none の保存結果は、対応の理由で未集計と分かる（Issue #569）', async () => {
      const request = { ...viewRequest, entity: 'esx01', entity_moid: 'host-10', sources: ['event', 'log'] }
      await openSnapshot(listItem({ view_request: request }), detailOf({ view_request: request, result: emptyViewResponse({ log_scope: 'none' }) }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(within(screen.getByRole('region', { name: '件数の推移' })).getByText(/^対象名と同じ表記のログには、.*エラーログは集計していません。/)).toBeVisible()
      expect(itemFilterGroup()).toHaveAccessibleDescription('（アラート・メトリクス・ログは不明）')
    })

    it('起点のない保存結果でも、狭い画面では一覧を先に置き、再集計すると元の順番に戻す', async () => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(1023)
        await openSnapshot(listItem(), detailOf())
        await screen.findByRole('note', { name: '保存結果を表示中' })
        const items = screen.getByRole('region', { name: '出来事の一覧' })
        const overview = screen.getByRole('region', { name: '件数の推移' })
        const clues = screen.getByRole('region', { name: '自動で見つけた手掛かり' })
        expect(after(items, overview)).toBe(true)
        expect(after(overview, clues)).toBe(true)
        setViewportWidth(1024)
        expect(after(overview, clues)).toBe(true)
        expect(after(clues, items)).toBe(true)
        setViewportWidth(1023)

        fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
        await answer(1, populated())
        expect(after(screen.getByRole('region', { name: '件数の推移' }), clues)).toBe(true)
        expect(after(clues, items)).toBe(true)
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    it('現在のデータと保存結果の間でも、別の保存結果へ移るときも、同じ ID の強調を引き継がない', async () => {
      const other = listItem({
        snapshot_id: '00000000-0000-4000-8000-0000000000bb',
        operator_note: '別の保存結果',
      })
      setup({ snapshots: [listItem(), other] })
      const response = markerResponse()
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf({ result: response })))
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${other.snapshot_id}`, () => jsonResponse({ ...other, result: response }))
      renderTimeline()
      await answer(0, response)
      fireEvent.click(overviewMarker(/^アラート 6 件/))
      expect(highlights()).toHaveLength(3)
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(highlightNotice()).toBeNull()
      expect(highlights()).toEqual([])

      fireEvent.click(overviewMarker(/^アラート 6 件/))
      expect(highlights()).toHaveLength(3)
      fireEvent.click(savedDetailsToggle())
      expect(savedDetails()).toBeVisible()
      fireEvent.click(screen.getByRole('button', { name: '別の保存結果' }))
      await waitFor(() => expect(savedDetails()).toHaveTextContent('運用メモ: 別の保存結果'))
      expect(savedDetailsToggle()).toHaveAttribute('aria-expanded', 'false')
      expect(savedDetails()).not.toBeVisible()
      expect(highlightNotice()).toBeNull()
      expect(highlights()).toEqual([])

      fireEvent.click(overviewMarker(/^アラート 6 件/))
      expect(highlights()).toHaveLength(3)

      fireEvent.click(savedDetailsToggle())
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1, response)
      expect(within(investigationHeader()).queryByRole('button', { name: '保存結果の詳細' })).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: '別の保存結果' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(savedDetailsToggle()).toHaveAttribute('aria-expanded', 'false')
      expect(savedDetails()).not.toBeVisible()
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(2, response)
      expect(highlightNotice()).toBeNull()
      expect(highlights()).toEqual([])
    })

    it('アラームを選択中に保存済みの結果を開くと、期間全体の保存された手掛かりを表示する', async () => {
      const clues = vi.fn(() => jsonResponse(ALARM_CLUES))
      setup({ snapshots: [listItem()] })
      harness.extra.set('/api/alarms/history', () => alarmHistoryResponse())
      harness.extra.set('/api/incident-timeline/alarm-clues', clues)
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf({ result: populated() })))
      window.history.replaceState(null, '', FIXED_IMPACT_HASH + '&min_score=40&sources=event,alert&cpu_threshold=90&memory_threshold=88')
      renderTimeline()
      await answer(0)
      fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
      await screen.findByRole('region', { name: 'アラームの手掛かり' })
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const lane = await screen.findByRole('button', { name: /VM CPU usage（alarm-vm）、重大/ })
      expect(lane).not.toHaveAccessibleName(/押すと自動で見つけた手掛かりの対象にします/)
      expect(screen.queryByRole('combobox', { name: '手掛かりを探すアラーム' })).toBeNull()
      expect(screen.getByRole('region', { name: '期間全体の手掛かり' })).toHaveTextContent('VmPoweredOffEvent')
      fireEvent.click(lane)
      expect(clues).toHaveBeenCalledTimes(1)
      expect(screen.queryByRole('region', { name: 'アラームの手掛かり' })).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1)
      expect(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })).toHaveValue('')
      expect(clues).toHaveBeenCalledTimes(1)
    })

    it('保存した結果を持つスナップショットだけ追加できる', async () => {
      setup({ snapshots: [listItem(), listItem({ snapshot_id: VC, operator_note: '条件のみ', has_result: false })] })
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: 'スナップショット' }))
      const saved = (await screen.findByRole('button', { name: '結果つきメモ' })).closest('li')!
      const conditionsOnly = screen.getByRole('button', { name: '条件のみ' }).closest('li')!
      expect(within(saved).getByRole('button', { name: 'インシデントに追加' })).toBeVisible()
      expect(within(conditionsOnly).queryByRole('button', { name: 'インシデントに追加' })).toBeNull()
    })

    it('空の運用メモは開くボタンでそのまま使い、補った名前は証跡に表示する', async () => {
      setup({ snapshots: [listItem({ operator_note: '' })] })
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
      harness.extra.set(`/api/incidents/${INCIDENT_ID}/snapshots`, () => jsonResponse({
        added: 1, results: [{ id: SNAPSHOT_ID, result: 'added', link_id: 1 }],
      }))
      renderTimeline()
      await answer(0)
      const snapshots = within(screen.getByRole('region', { name: 'スナップショット' }))
      fireEvent.click(snapshots.getByRole('button', { name: 'スナップショット' }))
      const row = within(await snapshots.findByRole('listitem'))
      expect(row.getByRole('button', { pressed: false })).toBeEmptyDOMElement()
      fireEvent.click(row.getByRole('button', { name: 'インシデントに追加' }))
      const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
      await dialog.findByRole('option', { name: INCIDENT_TITLE })
      fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
      fireEvent.click(dialog.getByRole('button', { name: '追加' }))
      const evidence = await screen.findByRole('list', { name: 'この画面から追加した証跡' })
      expect(evidence).toHaveTextContent(`スナップショット（${formatIsoInTimeZone(listItem().timestamp_utc, 'UTC')}）`)
    })

    it('viewer はスナップショットの保存や追加を押せず、保存結果を現在のデータで再集計できる', async () => {
      setup({ snapshots: [listItem(), listItem({ snapshot_id: VC, operator_note: '条件のみ', has_result: false })] })
      const saveRequest = vi.fn(() => jsonResponse({}))
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf()))
      harness.extra.set('/api/incident-timeline/snapshots/manual', (_url, init) => init?.method === 'POST'
        ? saveRequest()
        : new Response(null, { status: 404 }))
      renderTimeline({ viewer: true })
      await answer(0)
      expectViewerButton(screen.getByRole('button', { name: 'この範囲をチャットで分析' }))

      const snapshots = within(screen.getByRole('region', { name: 'スナップショット' }))
      fireEvent.click(snapshots.getByRole('button', { name: 'スナップショット' }))
      expectViewerButton(snapshots.getByRole('button', { name: 'スナップショットを保存' }))
      expect(snapshots.queryByRole('textbox', { name: '運用メモ（必須）' })).not.toBeInTheDocument()
      const saved = await snapshots.findByRole('button', { name: '結果つきメモ' })
      expectViewerButton(within(saved.closest('li')!).getByRole('button', { name: 'インシデントに追加' }))
      const conditionsOnly = snapshots.getByRole('button', { name: '条件のみ' }).closest('li')!
      expect(within(conditionsOnly).queryByRole('button', { name: 'インシデントに追加' })).not.toBeInTheDocument()
      expect(saveRequest).not.toHaveBeenCalled()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

      fireEvent.click(saved)
      const reaggregate = await screen.findByRole('button', { name: '現在のデータで再集計' })
      expect(reaggregate).toBeEnabled()
      fireEvent.click(reaggregate)
      await answer(1)
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
    })

    it('同じ調査条件の URL に履歴で戻ると保存時点の表示から通常表示に戻る', async () => {
      await openSnapshot(listItem(), detailOf())
      const banner = await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(banner).toHaveFocus()
      act(() => { window.dispatchEvent(new PopStateEvent('popstate')) })
      await answer(1, emptyViewResponse())
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
      expect(harness.calls[1].body).toMatchObject({ entity: 'esx01', vcenter_id: VC })
    })

    it('同じ節にある構成変更の保存時点と現在取得した差分を区別する', async () => {
      const request = { ...viewRequest, entity_moid: 'vm-10' }
      await openSnapshot(listItem({ view_request: request }), detailOf({
        view_request: request,
        result: populated({ highlights: {
          ...populated().highlights,
          config_changes: [{ ...CONFIG_CHANGE, entity_moid: 'vm-10' }],
          config_changes_total: 1,
        } }),
      }))
      const target = within(await screen.findByRole('region', { name: '絞った対象の影響範囲と変更' }))
      const card = within(target.getByRole('region', { name: '構成変更' }))
      expect(card.getByText('スナップショットの保存時点の構成変更')).toBeInTheDocument()
      expect(target.getByText(/^影響範囲・負荷の高い VM・構成の差分は、現在取得できる記録を参照しています。/)).toBeInTheDocument()
    })

    it('保存した結果の過去の検知は、保存した時点の値と書く（Issue #574）', async () => {
      const history = {
        status: 'recorded', reason: null, count: 1, last_first_utc: '2026-03-01T00:00:00Z',
        last_last_utc: '2026-03-01T00:10:00Z', recorded_since: '2026-02-01T00:00:00Z', window_days: 90,
      }
      const detection = { ...DETECTED_PATTERN, history }
      await openSnapshot(listItem(), detailOf({
        result: populated({ highlights: {
          ...populated().highlights,
          detected_patterns: [detection], detected_patterns_total: 1,
          detected_pattern_rows: [{ kind: 'detection', detection }], detected_pattern_rows_total: 1,
        } }),
      }))
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      expect(patterns.getByText(/^過去の検知（保存した時点）: .* 以降に 1 回（目安。前回 [^）]*）$/)).toBeVisible()
    })

    it('保存したホストと期間で現在の上位 VM を取得し、同じ区画に注記を表示する', async () => {
      const request = { ...viewRequest, entity_moid: 'host-10' }
      const topVms = vi.fn(() => jsonResponse({
        host_moid: 'host-10', is_host: true, host_peaks: [], metrics: [],
      }))
      await openSnapshot(listItem({ view_request: request }), detailOf({ view_request: request }), { topVms })
      const target = within(await screen.findByRole('region', { name: '絞った対象の影響範囲と変更' }))
      const ranking = await target.findByRole('region', { name: '負荷の高い VM' })
      expect(within(ranking).getByText(/このコレクタで収集していない/)).toBeVisible()
      expect(target.getAllByRole('region').map((region) => region.getAttribute('aria-labelledby'))).toEqual([
        target.getByRole('region', { name: '影響範囲' }).getAttribute('aria-labelledby'),
        target.getByRole('region', { name: '構成の差分' }).getAttribute('aria-labelledby'),
        target.getByRole('region', { name: '構成変更' }).getAttribute('aria-labelledby'),
        ranking.getAttribute('aria-labelledby'),
      ])
      expect(target.getByText(/^影響範囲・負荷の高い VM・構成の差分は、現在取得できる記録を参照しています。/)).toBeVisible()
      expect(topVms).toHaveBeenCalledWith(expect.stringContaining('host_moid=host-10'), expect.anything())
      expect(topVms).toHaveBeenCalledWith(expect.stringContaining('from=2026-03-10T00%3A00%3A00'), expect.anything())
    })

    it('保存結果を表示中にタブを往復しても、保存情報へフォーカスを戻さない', async () => {
      const { rerender } = await openSnapshot(listItem(), detailOf())
      const row = await rowButton(/VmPoweredOffEvent/)
      row.focus()
      for (const active of [false, true]) {
        rerender(
          <ThemeProvider>
            <TimeZoneProvider>
              <TimelinePanel onError={onError} active={active} />
            </TimeZoneProvider>
          </ThemeProvider>,
        )
      }
      expect(row).toHaveFocus()
    })

    it('保存した結果を表示中は、表示タイムゾーンを付けて保存結果の ZIP を GET する', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'America/New_York')
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(screen.getByRole('button', { name: /スナップショット「結果つきメモ」.+の調査資料を ZIP で出力/ })).toBeEnabled()
      const snapshotPath = `/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`
      harness.extra.delete(snapshotPath)
      const path = `${snapshotPath}/export`
      const fetchExport = vi.fn<(url: string, init?: RequestInit) => Response>(() => new Response(null, { status: 404 }))
      harness.extra.set(path, fetchExport)
      fireEvent.click(mainExport().getByRole('button', zipExport))
      expect(fetchExport).toHaveBeenCalledWith(`${path}?format=zip&time_zone=America%2FNew_York`, expect.objectContaining({ method: 'GET' }))
      expect(fetchExport.mock.calls[0][1]?.body).toBeUndefined()
      await waitFor(() => expect(mainExport().getByRole('status')).toHaveTextContent('スナップショットが見つかりません'))
      expect(within(investigationSteps()).getByRole('button', { name: /^4 記録して共有/ })).not.toHaveTextContent('（済み）')
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      expect(mainExport().getByRole('status')).toBeEmptyDOMElement()
    })

    it('スナップショット一覧で結果が無い行は理由を表示し、両方の出力を無効にする', async () => {
      const note = '調'.repeat(40)
      setup({ snapshots: [listItem({ has_result: false, operator_note: `${note}この続きは省略する` })] })
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      const row = within(await within(screen.getByRole('region', { name: 'スナップショット' })).findByRole('listitem'))
      const label = `スナップショット「${note}…」（3/10/26, 3:30:00 AM）の調査資料を`
      expect(row.getByRole('button', { name: `${label} Markdown で出力` })).toBeDisabled()
      expect(row.getByRole('button', { name: `${label} ZIP で出力` })).toBeDisabled()
      expect(row.getByText('結果が保存されていません。')).toBeInTheDocument()
    })

    it('一覧の行から出力中はほかの出力を無効にし、409 の案内を対象の行で読み上げる', async () => {
      setup({ snapshots: [
        listItem(),
        listItem({ snapshot_id: '00000000-0000-4000-8000-0000000000bb', operator_note: '別のメモ' }),
      ] })
      const path = `/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}/export`
      const detail = '結果が保存されていません。開いて再集計してから、今の表示を出力してください。'
      const fetchExport = vi.fn(() => jsonResponse({ detail }, 409, { 'X-VEA-Error-Code': 'snapshot_result_missing' }))
      harness.extra.set(path, fetchExport)
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      const markdown = await screen.findByRole('button', { name: /スナップショット「結果つきメモ」.+の調査資料を Markdown で出力/ })
      const otherRow = screen.getByRole('button', { name: /スナップショット「別のメモ」.+の調査資料を Markdown で出力/ })
      const top = mainExport().getByRole('button', zipExport)
      fireEvent.click(markdown)
      expect(markdown).toBeDisabled()
      expect(otherRow).toBeDisabled()
      expect(top).toBeDisabled()
      fireEvent.click(otherRow)
      fireEvent.click(top)
      expect(fetchExport).toHaveBeenCalledTimes(1)
      expect(fetchExport).toHaveBeenCalledWith(`${path}?format=md&time_zone=UTC`, expect.objectContaining({ method: 'GET' }))
      const status = screen.getByRole('status', { name: /スナップショット「結果つきメモ」.+の調査資料の出力状況/ })
      await waitFor(() => expect(status).toHaveTextContent(detail))
      expect(otherRow).toBeEnabled()
      expect(top).toBeEnabled()
    })

    it('保存済みの結果と保存日時の要約を表示し、現在のデータは取りに行かない', async () => {
      await openSnapshot(listItem(), detailOf())
      const note = await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(note).toHaveTextContent('保存結果を表示中')
      expect(note).toHaveTextContent(/保存 .*3\/10\/26.*3:30/)
      expect(await screen.findByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています。')
      expect(await rowButton(/VmPoweredOffEvent/)).toBeInTheDocument()
      // 条件には保存時の値が入る（URL にも反映）
      expect(screen.getByLabelText('対象（ホスト・VM 名）')).toHaveValue('esx01')
      expect(window.location.hash).toContain('from=2026-03-10T00%3A00%3A00.000Z')
      // 再集計の要求は出ていない（最初の読み込みの 1 本だけ）
      expect(harness.calls).toHaveLength(1)
    })

    it('保存した結果の対象・起点・期間で影響範囲を取得する', async () => {
      const savedRequest = { ...viewRequest, entity_moid: 'host-20', anchor: '2026-03-10T01:00:00Z' }
      const impact = vi.fn((url: string) => jsonResponse({ detail: url }, 404))
      await openSnapshot(listItem({ view_request: savedRequest }), detailOf({ view_request: savedRequest }), { impact })
      await within(await screen.findByRole('region', { name: '影響範囲' })).findByText('この vCenter は登録されていません。')
      expect(harness.calls).toHaveLength(1)
      expect(impact).toHaveBeenCalledTimes(1)
      expect(Object.fromEntries(new URL(impact.mock.calls[0][0], window.location.origin).searchParams)).toEqual({
        vcenter_id: VC, entity_moid: 'host-20',
        from: '2026-03-10T00:00:00.000Z', to: '2026-03-10T03:00:00.000Z', at: '2026-03-10T01:00:00.000Z',
      })
    })

    it('保存時の対象・期間で、現在残っている構成の差分を取得する', async () => {
      const savedRequest = { ...viewRequest, entity_moid: 'host-20' }
      const diffs = vi.fn<(url: string) => Response>(() => jsonResponse(configDiffResponse({
        items: [], total: 0, target: { moid: 'host-20', name: 'esx01', entity_type: 'HostSystem' },
      })))
      await openSnapshot(listItem({ view_request: savedRequest }), detailOf({ view_request: savedRequest }), { configDiffs: diffs })
      await screen.findByRole('region', { name: '構成の差分' })
      await configSection().findByText('esx01（現在残っている差分）')
      expect(diffs).toHaveBeenCalledTimes(1)
      expect(Object.fromEntries(new URL(diffs.mock.calls[0][0], window.location.origin).searchParams)).toEqual({
        vcenter_id: VC, entity_moid: 'host-20',
        from: '2026-03-10T00:00:00.000Z', to: '2026-03-10T03:00:00.000Z',
      })
      expect(harness.calls).toHaveLength(1)
    })

    it.each([
      ['null の（API が古い結果を読み直した形）', { detected_pattern_rows: null, detected_pattern_rows_total: null }],
      ['無い', {}],
    ])('検知の行が%s保存済みの結果では、保存した検知をカードに出す（Issue #573）', async (_, rows) => {
      const saved = populated({ from_utc: '2026-03-10T00:00:00Z', to_utc: '2026-03-10T03:00:00Z' })
      const detail = detailOf({ result: { ...saved, highlights: {
        ...saved.highlights, detected_patterns: [DETECTED_PATTERN], detected_patterns_total: 1, omitted_patterns: [], ...rows,
      } } })
      await openSnapshot(listItem(), detail)
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const patterns = within(await screen.findByRole('region', { name: '検知した障害パターン' }))
      expect(patterns.getByText(DETECTED_PATTERN.title)).toBeVisible()
      expect(patterns.getByText('esx-pattern')).toBeVisible()
      expect(screen.getByRole('tab', { name: /検知と変更（障害 1・/ })).toBeVisible()
    })

    it('検知や構成変更の項目が無い保存済みの結果も表示する', async () => {
      const detail = detailOf()
      expect(detail.result.highlights).not.toHaveProperty('detected_patterns')
      expect(detail.result.highlights).not.toHaveProperty('detected_patterns_total')
      expect(detail.result.highlights).not.toHaveProperty('omitted_patterns')
      await openSnapshot(listItem(), detail)
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const highlights = await screen.findByRole('region', { name: '期間全体の手掛かり' })
      expect(within(highlights).getByRole('heading', { name: '最初の兆候' })).toBeInTheDocument()
      expect(within(highlights).queryByRole('heading', { name: '検知した障害パターン' })).not.toBeInTheDocument()
      expect(screen.getByRole('tab', { name: /検知と変更（障害 未判定・変更 未判定・対象 / })).toBeVisible()
      expect(within(highlights).getByText('障害パターンの検知記録なし')).toBeVisible()
      expect(within(within(highlights).getByRole('region', { name: '構成変更' })).getByText('判定していません')).toBeInTheDocument()
      openClueComparison()
      expect(screen.queryByRole('region', { name: '初めて警告以上で出たログの型' })).not.toBeInTheDocument()
      expect(await rowButton(/VmPoweredOffEvent/)).toBeInTheDocument()
    })

    it.each([
      { log_patterns_backfill_pending: true, new_log_patterns: null },
      { log_patterns_backfill_pending: false, new_log_patterns: [] },
    ])('保存結果にログの判定状態があれば種別の選択にかかわらず表示する（%j）', async (highlights) => {
      const detail = detailOf({ result: emptyViewResponse({ highlights }) })
      await openSnapshot(listItem(), detail)
      await screen.findByRole('note', { name: '保存結果を表示中' })
      openClueComparison()
      const card = await screen.findByRole('region', { name: '初めて警告以上で出たログの型' })
      expect(card).toHaveTextContent(highlights.log_patterns_backfill_pending ? '埋め戻し中' : 'この期間に該当する型はありません')
    })

    it('旧スナップショット（比較の状態なし）では、判定していない旨を表示する', async () => {
      await openSnapshot(listItem(), detailOf({ result: emptyViewResponse() }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      openClueComparison()
      const card = await screen.findByRole('region', { name: '平常との比較' })
      expect(card).toHaveTextContent('判定していません（この機能の前に保存した結果）')
    })

    it.each(['host-20', null, undefined])('保存済みの moid（%s）に置き換え、再集計にも使う', async (entity_moid) => {
      window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
      const savedRequest = { ...viewRequest, entity_moid }
      await openSnapshot(listItem({ view_request: savedRequest }), detailOf({ view_request: savedRequest }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(harness.calls[0].body.entity_moid).toBe('vm-10')
      expect(new URLSearchParams(window.location.hash.split('?')[1]).get('entity_moid')).toBe(entity_moid ?? null)
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ entity: 'esx01', vcenter_id: VC })
      expect(harness.calls[1].body.entity_moid).toBe(entity_moid ?? undefined)
    })

    it('「現在のデータで再集計」を押すと、その条件で通常の表示に戻って読み直す', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await waitFor(() => expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('再集計中…'))
      expect(screen.queryByText(/表示は前の結果のまま/)).not.toBeInTheDocument()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({
        from: '2026-03-10T00:00:00.000Z',
        to: '2026-03-10T03:00:00.000Z',
        vcenter_id: VC,
        entity: 'esx01',
        min_score: 40,
        sources: ['event', 'alert'],
        metric_threshold_cpu_pct: 90,
        metric_threshold_memory_pct: 88,
      })
      await waitFor(() => expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument())
    })

    it('保存結果から外れても済んだ操作は保ち、調査の跡があれば 2・3 の段を要確認にする（4.3。段 4 は記録していないので付けない）', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const steps = within(investigationSteps())
      const second = steps.getByRole('button', { name: /^2 / })
      expect(second).not.toHaveTextContent(/（済み）$/)
      fireEvent.click(steps.getByRole('button', { name: '件数の推移を見る' }))
      expect(second).toHaveTextContent(/（済み）$/)
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1, populated())
      await waitFor(() => expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument())
      // 結果が保存時点から現在のデータに替わるので、要確認にする。済んだ操作は消さない。
      expect(second).toHaveTextContent(/（要確認）$/)
      expect(steps.getByRole('button', { name: /^4 / })).not.toHaveTextContent('要確認')
      // 状態の行に短い形で出し、説明は「詳しく」に畳む（決定 B）。
      const status = screen.getByRole('status', { name: 'タイムラインの読み込み' })
      // 読み込みの文が先、知らせが後ろ（狭い幅で省くのは知らせの側）。
      const notice = within(investigationHeader()).getByRole('status', { name: '条件変更の知らせ' })
      expect(status.nextElementSibling).toBe(notice)
      expect(notice).toHaveTextContent(/^2・3 の段は要確認です。$/)
      expect(status.textContent).toMatch(/^\d+ 件の出来事を表示しています/)
      const header = within(investigationHeader())
      expect(header.queryByRole('region', { name: '表示結果の注記' })).not.toBeInTheDocument()
      fireEvent.click(header.getByRole('button', { name: '詳しく' }))
      expect(within(header.getByRole('region', { name: '表示結果の注記' })).getByRole('note')).toHaveTextContent(
        '保存結果から現在のデータに替えたため、2・3 の段の結果は前と変わっています。',
      )
      fireEvent.click(steps.getByRole('button', { name: '件数の推移を見る' }))
      expect(second).toHaveTextContent(/（済み）$/)
    })

    it('保存結果の表示中に件数の推移で拡大しても、拡大した段 2 は要確認にしない（拡大してから済みにする）', async () => {
      // 件数の推移の棒が結果の期間の中にあるよう、既定の結果をそのまま保存結果にする。
      await openSnapshot(listItem(), detailOf({ result: populated() }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const steps = within(investigationSteps())
      fireEvent.click(steps.getByRole('button', { name: '件数の推移を見る' }))
      const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
      chart.focus()
      fireEvent.keyDown(chart, { key: 'ArrowRight' })
      fireEvent.keyDown(chart, { key: 'Enter' })
      await answer(1, populated())
      await waitFor(() => expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument())
      expect(steps.getByRole('button', { name: /^2 / })).toHaveTextContent(/（済み）$/)
      expect(steps.getByRole('button', { name: /^3 / })).toHaveTextContent(/（要確認）$/)
      // この経路だけは、拡大の知らせより要確認を状態の行に出す（保存結果から現在のデータへ替わる方が重い）。
      const note = within(investigationHeader()).getByRole('status', { name: '条件変更の知らせ' })
      expect(note).toHaveTextContent(/^3 の段は要確認です。$/)
      // 拡大の説明は「詳しく」に残す。
      expect(within(investigationHeader()).getByText('拡大したため、手掛かりと一覧は新しい期間の結果です。')).toBeInTheDocument()
    })

    it('保存結果の表示中に「ここを起点にする」で外れたときも、状態の行は起点の知らせより要確認にする', async () => {
      await openSnapshot(listItem(), detailOf({ result: populated() }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(within(investigationSteps()).getByRole('button', { name: '件数の推移を見る' }))
      const alertRow = await rowButton(/CPU 高負荷: 発火/)
      fireEvent.click(alertRow)
      fireEvent.click(within(alertRow.closest('li')!).getByRole('button', { name: 'ここを起点にする' }))
      await answer(1, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))
      await waitFor(() => expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument())
      const note = within(investigationHeader()).getByRole('status', { name: '条件変更の知らせ' })
      expect(note).toHaveTextContent(/^2・3 の段は要確認です。$/)
      expect(within(investigationHeader()).getByText('起点を付けて読み直したため、手掛かりと一覧は新しい起点の結果です。')).toBeInTheDocument()
    })

    it('調査の跡が無いまま保存結果から外れたときは、要確認にしない', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1, populated())
      await waitFor(() => expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument())
      expect(within(investigationSteps()).getByRole('button', { name: /^2 / })).not.toHaveTextContent('要確認')
      expect(within(investigationHeader()).queryByText(/の段の結果は前と変わっています。/)).not.toBeInTheDocument()
    })

    it('保存結果からの再集計に失敗すると次の再読み込みは通常の表示になる', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const status = screen.getByRole('status', { name: 'タイムラインの読み込み' })
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await waitFor(() => expect(status).toHaveTextContent(/^再集計中…$/))
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      await act(async () => harness.calls[1].resolve(jsonResponse({ detail: '一時的なエラー' }, 500)))
      fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
      await waitFor(() => expect(status).toHaveTextContent(/^読み込み中…$/))
      await answer(2)
    })

    it('条件を変えると、保存済みの内容が黙って入れ替わらず、通常の表示に戻って読み直す', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(screen.getByLabelText('アラート'))
      loadDraft()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body.sources).toEqual(['event'])
      await waitFor(() => expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument())
    })

    it('保存済みの結果を表示している間は、新しいスナップショットを保存できない', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.change(screen.getByLabelText('運用メモ（必須）'), { target: { value: 'x' } })
      expect(screen.getByRole('button', { name: 'スナップショットを保存' })).toBeDisabled()
    })

    it('「選択期間のアラーム」は、読み込んだ期間と vCenter・対象で取り、保存済みの結果の表示中は別途取得と分かる', async () => {
      const history = vi.fn<(url: string) => ReturnType<typeof jsonResponse>>(() => jsonResponse({ items: [], next_cursor: null, red_count: 1, yellow_count: 0 }))
      setup({ snapshots: [listItem()] })
      harness.extra.set('/api/alarms/history', history)
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf()))
      window.history.replaceState(null, '', FIXED_IMPACT_HASH)
      renderTimeline()
      await answer(0)
      const region = within(await screen.findByRole('region', { name: '選択期間のアラーム' }))
      expect(region.getByText(/アプリが 2 分ごとに取得/)).toBeInTheDocument()
      await waitFor(() => expect(history).toHaveBeenCalled())
      const url = new URL(history.mock.calls[0][0], 'http://x')
      expect(url.searchParams.get('from')).toBe('2026-03-22T00:00:00.000Z')
      expect(url.searchParams.get('to')).toBe('2026-03-22T01:00:00.000Z')
      expect(url.searchParams.get('vcenter_id')).toBe(VC)
      expect(url.searchParams.get('entity_moid')).toBe('vm-10')
      expect(screen.queryByText(/保存時点の内容ではなく、現在の記録から別途取得/)).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(await screen.findByText(/保存時点の内容ではなく、現在の記録から別途取得/)).toBeInTheDocument()
      await waitFor(() => {
        const last = new URL(history.mock.calls[history.mock.calls.length - 1][0], 'http://x')
        expect(last.searchParams.get('from')).toBe('2026-03-10T00:00:00.000Z')
        expect(last.searchParams.get('to')).toBe('2026-03-10T03:00:00.000Z')
        expect(last.searchParams.get('vcenter_id')).toBe(VC)
      })
    })

    describe('保存した結果の影響範囲・原因 VM・期間のアラーム（Issue #578 の PR G2）', () => {
      const savedInterval = {
        id: 'iv-1', vcenter_id: VC, vcenter_name: 'vc-main', alarm_key: 'k', alarm_name: '保存したアラーム', alarm_moid: 'alarm-1',
        entity_name: 'esx-saved', entity_moid: 'host-1', entity_type: 'HostSystem',
        triggered_at: '2026-03-22T00:30:00+00:00', last_triggered_at: '2026-03-22T00:30:00+00:00',
        first_seen_at: '2026-03-22T00:30:00+00:00', last_seen_at: '2026-03-22T00:40:00+00:00',
        ended_at: null, end_reason: null, gap_count: 0, max_severity: 'red', last_severity: 'red', acknowledged: false, state: 'open',
      }
      const savedImpact = {
        target: { moid: 'host-1', entity_type: 'HostSystem', name: 'esx-saved' },
        at: '2026-03-10T00:10:00+00:00', status: 'ok', recorded_since: '2026-03-01T00:00:00+00:00',
        last_success_at: '2026-03-10T00:05:00+00:00', observed_before: null, observed_after: null,
        groups: [{ relation: 'vms', items: [{ moid: 'vm-saved', entity_type: 'VirtualMachine', name: 'guest-saved', removed: false }], total: 1 }],
        changes: { items: [], total: 0 }, luns: null,
      }
      const savedTopVms = {
        host_moid: 'host-1', is_host: true,
        host_peaks: [{ metric_key: 'host.cpu.usage_pct', peak_value: 91, peak_at_utc: '2026-03-10T00:20:00+00:00' }],
        metrics: [{ metric_key: 'vm.cpu.usage_pct', vms: [{ vm_moid: 'vm-saved', name: 'guest-saved', peak_value: 88, peak_at_utc: '2026-03-10T00:20:00+00:00', points: 3 }] }],
      }
      const savedWith = (extra: Record<string, unknown>) => detailOf({
        view_request: { ...viewRequest, entity: null, entity_moid: 'host-1' },
        result: { ...populated(), ...extra },
      })
      const live = () => {
        const calls = { impact: vi.fn(() => jsonResponse(savedImpact)), topVms: vi.fn(() => jsonResponse(savedTopVms)), alarms: vi.fn(() => jsonResponse({ items: [], next_cursor: null, red_count: 0, yellow_count: 0 })) }
        return calls
      }
      const openSaved = async (detail: unknown, calls: ReturnType<typeof live>) => {
        await openSnapshot(listItem({ view_request: { ...viewRequest, entity: null, entity_moid: 'host-1' } }), detail, {
          impact: calls.impact, topVms: calls.topVms,
        })
        harness.extra.set('/api/alarms/history', calls.alarms)
        await screen.findByRole('note', { name: '保存結果を表示中' })
      }

      it('3 つとも保存した値で出し、今の記録を引き直さない', async () => {
        const calls = live()
        await openSaved(savedWith({
          impact: savedImpact, top_vms: savedTopVms, omitted_sections: [],
          alarm_intervals: { items: [savedInterval], total: 3, truncated: true, observations: [{ vcenter_id: VC, vcenter_name: 'vc-main', status: 'ready' }] },
        }), calls)
        const impact = within(await screen.findByRole('region', { name: '影響範囲' }))
        expect(impact.getByText(/保存の時点の値です/)).toBeInTheDocument()
        expect(impact.getByRole('button', { name: 'guest-saved で絞る' })).toBeInTheDocument()
        // 保存していないマウントとパスの変化は、黙って消さずに書く。最後の収集は保存した値の時刻
        expect(impact.getByText(/^マウントとパスの変化は保存していません。/)).toBeInTheDocument()
        expect(impact.getByText(/最後の収集 \S.*:05:00.*（保存の時点）/)).toBeInTheDocument()
        expect(screen.getByText(/^保存した結果を開いています。構成の差分は、現在取得できる記録を参照しています。$/)).toBeInTheDocument()
        const topVms = within(screen.getByRole('region', { name: '負荷の高い VM' }))
        expect(topVms.getByText(/guest-saved/)).toBeInTheDocument()
        const alarms = within(screen.getByRole('region', { name: '選択期間のアラーム' }))
        expect(alarms.getByText('保存したアラーム')).toBeInTheDocument()
        expect(alarms.getByText('保存の時点の区間です（状態も保存の時点のもの）。全 3 件のうち 1 件を保存しています。')).toBeInTheDocument()
        expect(alarms.queryByText(/別途取得/)).not.toBeInTheDocument()
        // グラフの帯も保存した区間で描く。件数は保存した全件数で、上限で切れたことを添える
        expect(screen.getByRole('button', { name: /選択期間のアラームを見る（3 件）/ })).toBeInTheDocument()
        expect(screen.getByText('保存の時点の区間です（全 3 件のうち 1 件を保存しています）。')).toBeInTheDocument()
        // 見出しの重大・警告は保存した分だけから数えたと分かるようにする（切れた分が警告かもしれない）
        expect(screen.getByText('保存した 1 件のうち重大 1 件')).toBeInTheDocument()
        expect(screen.getByText('保存の時点・保存した 1 件のうち警告 0 件（全 3 件）')).toBeInTheDocument()
        expect(screen.queryByText(/重大アラーム/)).toBeNull()
        expect(calls.impact).not.toHaveBeenCalled()
        expect(calls.topVms).not.toHaveBeenCalled()
        expect(calls.alarms).not.toHaveBeenCalled()
      })

      it('切れていない区間は帯に保存の時点と書き、観測していない vCenter があれば入っていない区間があると書く', async () => {
        const calls = live()
        await openSaved(savedWith({
          impact: savedImpact, top_vms: savedTopVms, omitted_sections: [],
          // 全件数が保存した件数より少ない形でも、件数を矛盾させない
          alarm_intervals: { items: [savedInterval], total: 0, truncated: false, observations: [{ vcenter_id: VC, vcenter_name: 'vc-main', status: 'failed' }] },
        }), calls)
        expect(await screen.findByText('保存の時点の区間です。')).toBeInTheDocument()
        expect(screen.getByRole('button', { name: /選択期間のアラームを見る（1 件）/ })).toBeInTheDocument()
        expect(screen.getByText('重大アラーム 1 件')).toBeInTheDocument()
        expect(screen.getByText('保存の時点・警告 0 件')).toBeInTheDocument()
        const alarms = within(screen.getByRole('region', { name: '選択期間のアラーム' }))
        expect(alarms.getByText('保存したアラーム')).toBeInTheDocument()
        expect(alarms.getByText('アラームの観測（保存の時点）: vc-main は取得に失敗している。観測していない間の区間は入っていません。')).toBeInTheDocument()
        expect(alarms.queryByText(/全 0 件/)).toBeNull()
        expect(calls.alarms).not.toHaveBeenCalled()
      })

      it('外した節・0 件・種類が分からない対象を、異常が無かったとは読めない文で出す', async () => {
        const calls = live()
        await openSaved(savedWith({
          impact: { ...savedImpact, target: { ...savedImpact.target, entity_type: null } },
          omitted_sections: [],
          alarm_intervals: { items: [], total: 0, truncated: false, observations: [{ vcenter_id: VC, vcenter_name: 'vc-main', status: 'disabled' }] },
        }), calls)
        expect(await screen.findByText('対象の種類が分からないため入れていません。')).toBeInTheDocument()
        const alarms = within(screen.getByRole('region', { name: '選択期間のアラーム' }))
        expect(alarms.getByText('記録された区間はありません（アラームの観測（保存の時点）: vc-main は観測していない（無効））。')).toBeInTheDocument()
        expect(alarms.getByText('観測していないため、アラームが無かったとは言えません。')).toBeInTheDocument()
        expect(alarms.queryByText(/発生していたアラームはありません/)).not.toBeInTheDocument()
        expect(calls.alarms).not.toHaveBeenCalled()
      })

      it('大きさの上限で外した節は理由だけを出し、引き直さない', async () => {
        const calls = live()
        await openSaved(savedWith({ omitted_sections: ['impact', 'top_vms', 'alarm_intervals'] }), calls)
        await waitFor(() => expect(screen.getAllByText('大きさの上限のため入れていません。')).toHaveLength(3))
        // 値の無い欄があっても、区画の注記は値があるとは言い切らない
        expect(screen.getByText('保存した結果を開いています。構成の差分は、現在取得できる記録を参照しています。')).toBeInTheDocument()
        expect(screen.getByText('保存した結果に入っていません', { exact: true })).toBeInTheDocument()
        expect(calls.impact).not.toHaveBeenCalled()
        expect(calls.topVms).not.toHaveBeenCalled()
        expect(calls.alarms).not.toHaveBeenCalled()
      })

      it('欄が無い保存は今までどおり現在の記録から取り、保存した結果に無い理由を添える', async () => {
        const calls = live()
        await openSaved(savedWith({}), calls)
        await waitFor(() => expect(calls.impact).toHaveBeenCalled())
        await waitFor(() => expect(calls.alarms).toHaveBeenCalled())
        expect(screen.getByText(/影響範囲・負荷の高い VM・構成の差分は、現在取得できる記録を参照しています。この機能の前の保存、または大きさの上限のため、保存した結果に入っていません。/)).toBeInTheDocument()
        const alarms = within(screen.getByRole('region', { name: '選択期間のアラーム' }))
        expect(alarms.getByText(/この機能の前の保存、または大きさの上限のため、保存した結果に入っていません。/)).toBeInTheDocument()
      })
    })

    it('保存済みの結果の表示中は、保存した期間と vCenter をチャットへ渡す（現在の期間ではない）', async () => {
      const onOpen = vi.fn()
      setup({ snapshots: [listItem()] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf()))
      renderTimeline({ onOpenInChat: onOpen })
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(screen.getByRole('button', { name: 'この範囲をチャットで分析' }))
      expect(onOpen).toHaveBeenCalledWith({
        from: '2026-03-10T00:00:00.000Z',
        to: '2026-03-10T03:00:00.000Z',
        vcenterId: VC,
        // 保存した要求で絞っていた対象・種別・最小スコア・しきい値は、渡さずに知らせる
        narrowedBy: ['対象', '種別', '最小スコア', 'しきい値'],
        fromSavedSnapshot: true,
      })
    })

    it('チャットが受け付けない長さ（90 日超）の期間は、押せず理由を示す', async () => {
      const onOpen = vi.fn()
      const long = { from: '2026-01-01T00:00:00Z', to: '2026-06-01T00:00:00Z' }
      setup({ snapshots: [listItem({ ...long, view_request: { ...viewRequest, ...long } })] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
        jsonResponse(detailOf({ ...long, view_request: { ...viewRequest, ...long } })),
      )
      renderTimeline({ onOpenInChat: onOpen })
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const button = screen.getByRole('button', { name: 'この範囲をチャットで分析' })
      expect(button).toBeDisabled()
      expect(button.parentElement).toHaveTextContent('期間は 90 日以内にしてください。')
      expect(button).toHaveAccessibleDescription('期間は 90 日以内にしてください。')
      fireEvent.click(button)
      expect(onOpen).not.toHaveBeenCalled()
    })

    it('has_result が false の旧データは、view_request が無ければ from/to/vcenter_id だけを条件に写して再集計する', async () => {
      setup({ snapshots: [listItem({ has_result: false, view_request: null })] })
      window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({
        from: '2026-03-10T00:00:00.000Z',
        to: '2026-03-10T03:00:00.000Z',
        vcenter_id: VC,
      })
      expect(harness.calls[0].body.entity_moid).toBe('vm-10')
      expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
      expect(harness.calls[1].body).not.toHaveProperty('entity')
      expect(window.location.hash).not.toContain('entity_moid')
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
      expect(screen.getByRole('note', { name: '読み込みの注記' })).toHaveTextContent('保存した条件で現在のデータを集計')
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      await answer(2, emptyViewResponse())
      expect(screen.queryByRole('note', { name: '読み込みの注記' })).not.toBeInTheDocument()
    })

    it.each(['host-20', undefined])('結果の無い旧データは保存済みの moid（%s）を使って再集計する', async (entity_moid) => {
      window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
      setup({ snapshots: [listItem({ has_result: false, view_request: { ...viewRequest, entity_moid } })] })
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await answer(1, emptyViewResponse())
      expect(harness.calls[0].body.entity_moid).toBe('vm-10')
      expect(harness.calls[1].body).toMatchObject({ entity: 'esx01', vcenter_id: VC })
      expect(harness.calls[1].body.entity_moid).toBe(entity_moid)
      expect(new URLSearchParams(window.location.hash.split('?')[1]).get('entity_moid')).toBe(entity_moid ?? null)
    })

    it('起点を含む保存結果の条件で再集計すると、保存結果の入口として段 1 から始め（段 3 の起点付きにしない）、狭い画面では一覧を先に置く', async () => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(1023)
        const anchor = '2026-03-10T01:00:00Z'
        // 対象は moid まで決めておく（名前だけだと段 1 の「対象が未確定」になる）。
        setup({ snapshots: [listItem({ has_result: false, view_request: { ...viewRequest, entity_moid: 'host-20', anchor } })] })
        renderTimeline()
        await answer(0, emptyViewResponse())
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
        await answer(1, populated({ anchor_utc: anchor }))
        expect(harness.calls[1].body.anchor).toBe('2026-03-10T01:00:00.000Z')
        expect(within(investigationSteps()).getByRole('button', { name: /^1 / })).toHaveAttribute('aria-current', 'step')
        // 保存結果を持たない再集計なので、「保存結果を確かめる」は勧めない。
        const next = within(within(investigationHeader()).getByRole('group', { name: '次にすること' }))
        expect(next.queryByRole('button', { name: '保存結果を確かめる' })).not.toBeInTheDocument()
        expect(next.getByRole('button', { name: '手掛かりを見る' })).toBeVisible()
        expect(after(screen.getByRole('region', { name: '出来事の一覧' }), screen.getByRole('region', { name: '件数の推移' }))).toBe(true)
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    it('保存結果は段 1 から始め、「保存結果を確かめる」で詳細を開き、再集計で外れても済んだ操作を保って勧めから外す', async () => {
      const decided = { ...viewRequest, entity_moid: 'host-20', anchor: '2026-03-10T01:00:00Z' }
      await openSnapshot(listItem({ view_request: decided }), detailOf({ view_request: decided }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const steps = within(investigationSteps())
      const next = within(within(investigationHeader()).getByRole('group', { name: '次にすること' }))
      // 起点を含んでいても、保存結果の入口（段 1）から始める。
      expect(steps.getByRole('button', { name: /^1 / })).toHaveAttribute('aria-current', 'step')
      const details = screen.getByRole('button', { name: '保存結果の詳細' })
      expect(details).toHaveAttribute('aria-expanded', 'false')
      fireEvent.click(next.getByRole('button', { name: '保存結果を確かめる' }))
      expect(details).toHaveAttribute('aria-expanded', 'true')
      expect(screen.getByRole('note', { name: '保存結果を表示中' })).toHaveFocus()
      expect(next.queryByRole('button', { name: '保存結果を確かめる' })).not.toBeInTheDocument()
      fireEvent.click(next.getByRole('button', { name: '手掛かりを見る' }))
      expect(steps.getByRole('button', { name: /^2 / })).toHaveTextContent(/（済み）$/)
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1, populated({ anchor_utc: '2026-03-10T01:00:00Z' }))
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
      // 保存結果から外れると、起点があるので起点付きの順になる。段の状態と済んだ操作は作り直さない（4.3）。
      // 調査の跡（段 2 の済み）があるので、2〜4 の段を要確認にする。
      expect(steps.getByRole('button', { name: /^2 / })).toHaveAttribute('aria-current', 'step')
      expect(steps.getByRole('button', { name: /^2 / })).toHaveTextContent(/（要確認）$/)
      expect(next.queryByRole('button', { name: '保存結果を確かめる' })).not.toBeInTheDocument()
      // 要確認の段のうち最も前の段 2 の操作を、起点付きの順でも先に勧める（3.5 の 2）。
      fireEvent.click(next.getByRole('button', { name: '手掛かりを見る' }))
      expect(steps.getByRole('button', { name: /^2 / })).toHaveTextContent(/（済み）$/)
      // 段 2 が済むと、次の要確認の段 3 の「起点付近へ移動」。
      expect(next.getByRole('button', { name: '起点付近へ移動' })).toBeVisible()
    })

    it('別の保存結果を開き直すと、「保存結果を確かめる」で開いた詳細を引き継がない', async () => {
      const other = listItem({ snapshot_id: '00000000-0000-4000-8000-0000000000bb', operator_note: '別の保存結果' })
      const decided = { ...viewRequest, entity_moid: 'host-20' }
      setup({ snapshots: [listItem({ view_request: decided }), { ...other, view_request: decided }] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse(detailOf({ view_request: decided })))
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${other.snapshot_id}`, () => jsonResponse({ ...other, view_request: decided, result: populated() }))
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const next = within(within(investigationHeader()).getByRole('group', { name: '次にすること' }))
      fireEvent.click(next.getByRole('button', { name: '保存結果を確かめる' }))
      expect(screen.getByRole('button', { name: '保存結果の詳細' })).toHaveAttribute('aria-expanded', 'true')
      fireEvent.click(screen.getByRole('button', { name: '別の保存結果' }))
      await screen.findByText('運用メモ: 別の保存結果')
      expect(screen.getByRole('button', { name: '保存結果の詳細' })).toHaveAttribute('aria-expanded', 'false')
      expect(next.getByRole('button', { name: '保存結果を確かめる' })).toBeVisible()
    })

    it('起点の無い保存結果の条件で再集計しても、狭い画面では一覧を先に置く（保存結果の入口）', async () => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(1023)
        setup({ snapshots: [listItem({ has_result: false, view_request: { ...viewRequest, entity_moid: 'host-20' } })] })
        renderTimeline()
        await answer(0, emptyViewResponse())
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
        await answer(1, populated())
        expect(harness.calls[1].body).not.toHaveProperty('anchor')
        expect(after(screen.getByRole('region', { name: '出来事の一覧' }), screen.getByRole('region', { name: '件数の推移' }))).toBe(true)
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    it('詳細が結果なし（保存時のスキーマと合わない）で返ったら、view_request の条件で再集計に落ちる', async () => {
      await openSnapshot(listItem(), detailOf({ has_result: false, result: null }))
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ entity: 'esx01', min_score: 40, sources: ['event', 'alert'] })
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
    })

    it('詳細の取得中に条件を変えたら、後から届いた保存済みの結果で上書きしない', async () => {
      let release: (r: Response) => void = () => {}
      setup({ snapshots: [listItem()] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
        new Promise<Response>((res) => {
          release = res
        }) as unknown as Response,
      )
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      fireEvent.click(screen.getByLabelText('アラート'))
      loadDraft()
      await answer(1, emptyViewResponse())
      await act(async () => {
        release(jsonResponse(detailOf()))
      })
      await act(async () => {
        await new Promise((r) => setTimeout(r, 30))
      })
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
      expect((screen.getByLabelText('アラート') as HTMLInputElement).checked).toBe(false)
      // 選択の表示も、取得に失敗・捨てられたときは元に戻る
      expect(screen.getByRole('button', { name: '結果つきメモ' })).toHaveAttribute('aria-pressed', 'false')
    })

    it('続けて別のスナップショットを選んだら、先の詳細は捨てる', async () => {
      const second = listItem({ snapshot_id: '00000000-0000-4000-8000-0000000000bb', operator_note: '二つ目' })
      let releaseFirst: (r: Response) => void = () => {}
      setup({ snapshots: [listItem(), second] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
        new Promise<Response>((res) => {
          releaseFirst = res
        }) as unknown as Response,
      )
      harness.extra.set('/api/incident-timeline/snapshots/manual/00000000-0000-4000-8000-0000000000bb', () =>
        jsonResponse({ ...detailOf(), snapshot_id: second.snapshot_id, operator_note: '二つ目' }),
      )
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      fireEvent.click(await screen.findByRole('button', { name: '二つ目' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(savedDetails()).toHaveTextContent('二つ目')
      await act(async () => {
        releaseFirst(jsonResponse(detailOf()))
      })
      await act(async () => {
        await new Promise((r) => setTimeout(r, 30))
      })
      expect(savedDetails()).toHaveTextContent('二つ目')
    })

    it('先に選んだ詳細が、後に選んだ詳細より先に届いても、後に選んだほうだけを表示する', async () => {
      const secondId = '00000000-0000-4000-8000-0000000000cc'
      const second = listItem({ snapshot_id: secondId, operator_note: '二つ目' })
      let releaseFirst: (r: Response) => void = () => {}
      let releaseSecond: (r: Response) => void = () => {}
      setup({ snapshots: [listItem(), second] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
        new Promise<Response>((res) => {
          releaseFirst = res
        }) as unknown as Response,
      )
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${secondId}`, () =>
        new Promise<Response>((res) => {
          releaseSecond = res
        }) as unknown as Response,
      )
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      const first = await screen.findByRole('button', { name: '結果つきメモ' })
      fireEvent.click(first)
      fireEvent.click(await screen.findByRole('button', { name: '二つ目' }))
      await act(async () => {
        releaseFirst(jsonResponse(detailOf()))
        await new Promise((r) => setTimeout(r, 30))
      })
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
      await act(async () => {
        releaseSecond(jsonResponse({ ...detailOf(), snapshot_id: secondId, operator_note: '二つ目' }))
      })
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(savedDetails()).toHaveTextContent('二つ目')
    })

    it('view_request が読めない結果つきスナップショットでも、保存済みの結果を表示でき、再集計は from/to/vcenter_id になる', async () => {
      await openSnapshot(listItem({ view_request: null }), detailOf({ view_request: null }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ from: '2026-03-10T00:00:00.000Z', to: '2026-03-10T03:00:00.000Z', vcenter_id: VC })
    })

    it.each(['host-20', undefined])('保存済みの結果が読めないときは注記し、保存済みの moid（%s）で再集計する', async (entity_moid) => {
      window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}&entity=vm-a&entity_moid=vm-10`)
      const bad = detailOf({
        view_request: { ...viewRequest, entity_moid },
        result: { ...populated(), items: [{ ...populated().items[0], kind: 'k8s' }] },
      })
      await openSnapshot(listItem({ view_request: { ...viewRequest, entity_moid: 'host-99' } }), bad)
      await answer(1, emptyViewResponse())
      expect(harness.calls[0].body.entity_moid).toBe('vm-10')
      expect(harness.calls[1].body).toMatchObject({ entity: 'esx01', vcenter_id: VC })
      expect(harness.calls[1].body.entity_moid).toBe(entity_moid)
      expect(new URLSearchParams(window.location.hash.split('?')[1]).get('entity_moid')).toBe(entity_moid ?? null)
      expect(await screen.findByRole('note', { name: '読み込みの注記' })).toHaveTextContent(
        '保存時点の結果はいまの形式で読めないため、現在のデータで再集計しました',
      )
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
    })

    it('バックエンドが結果を読めなかったとき（has_result が false）も同じ注記を出す', async () => {
      await openSnapshot(listItem(), detailOf({ has_result: false, result: null }))
      await answer(1, emptyViewResponse())
      expect(await screen.findByRole('note', { name: '読み込みの注記' })).toHaveTextContent('いまの形式で読めない')
    })

    it('再集計のあいだ、スナップショットを開く前の結果を新しい条件の下に出さない', async () => {
      setup({ snapshots: [listItem()] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
        jsonResponse(detailOf({ result: emptyViewResponse({ from_utc: '2026-03-10T00:00:00Z' }) })),
      )
      renderTimeline()
      await answer(0, populated())
      expect(await rowButton(/VmPoweredOffEvent/)).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      fireEvent.click(screen.getByRole('button', { name: '現在のデータで再集計' }))
      await waitFor(() => expect(harness.calls.length).toBe(2))
      expect(screen.queryByRole('list', { name: '出来事の一覧' })).not.toBeInTheDocument()
      expect(screen.queryByText(/読み込んだ期間/)).not.toBeInTheDocument()
    })

    it('直近 1 時間から別の期間のスナップショットを開くと、条件バーの期間と入力欄が保存した期間になり、終わりだけを替えて読み込むと始まりは保存した期間のまま再集計する', async () => {
      vi.setSystemTime(new Date('2027-03-10T04:00:00Z'))
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-10')
      expect(screen.getByLabelText('開始時刻')).toHaveValue('00:00')
      expect(screen.getByLabelText('終了日')).toHaveValue('2026-03-10')
      expect(screen.getByLabelText('終了時刻')).toHaveValue('03:00')
      expect(screen.getByText('固定期間: 2026/03/10 00:00 〜 03:00（3時間）', { selector: '.timeline-bar__range-label' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: '直近 1 時間' })).toHaveAttribute('aria-pressed', 'false')
      expect(screen.getByLabelText('対象（ホスト・VM 名）')).toHaveValue('esx01')
      expect((screen.getByLabelText('アラート') as HTMLInputElement).checked).toBe(true)
      expect((screen.getByLabelText('ログ') as HTMLInputElement).checked).toBe(false)
      // 何も替えずに「この期間にする」を押しても、保存した期間と同じなので下書きにならない。
      fireEvent.click(screen.getByRole('button', { name: 'この期間にする' }))
      expect(screen.queryByRole('button', { name: 'この条件で読み込む' })).not.toBeInTheDocument()
      fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '03:30' } })
      fireEvent.click(screen.getByRole('button', { name: 'この期間にする' }))
      loadDraft()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({
        from: '2026-03-10T00:00:00.000Z',
        to: '2026-03-10T03:30:59.000Z',
        entity: 'esx01',
        min_score: 40,
        sources: ['event', 'alert'],
      })
    })

    it('保存済みの結果の表示中は「更新」を押せない（再集計は専用のボタン）', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      const refresh = screen.getByRole('button', { name: '更新' })
      expect(refresh).toBeDisabled()
      expect(refresh).toHaveAttribute('title', expect.stringContaining('再集計'))
    })

    it('注記に、保持期間を過ぎた元データの行の出口が空になることと、絞り込みは現在のデータになることを書く', async () => {
      await openSnapshot(listItem(), detailOf())
      fireEvent.click(await screen.findByRole('button', { name: '保存結果の詳細' }))
      const details = screen.getByRole('region', { name: '保存結果の詳細' })
      expect(details).toHaveTextContent('保持期間')
      expect(details).toHaveTextContent('「イベント」')
      expect(details).toHaveTextContent('この対象で絞る')
    })

    it('保存済みの結果の表示中に URL（入口リンク）が変わったら、通常の表示に戻って読み直す', async () => {
      await openSnapshot(listItem(), detailOf())
      await screen.findByRole('note', { name: '保存結果を表示中' })
      await act(async () => {
        window.history.replaceState(null, '', '/#/timeline?range=6h&entity=other')
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ entity: 'other' })
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
    })

    it('保存した日時はサーバの created_at を使い、一覧にも出す', async () => {
      await openSnapshot(
        listItem({ created_at: '2026-03-11T05:06:07Z' }),
        detailOf({ created_at: '2026-03-11T05:06:07Z' }),
      )
      expect(await screen.findByRole('note', { name: '保存結果を表示中' })).toHaveTextContent(/3\/11\/26.*5:06/)
      expect(screen.getByText(/3\/11\/26.*5:06/, { selector: '.timeline-snapshots__time' })).toBeInTheDocument()
    })

    it('詳細の取得に失敗したらエラーを出し、表示は変えない', async () => {
      onError.mockClear()
      setup({ snapshots: [listItem()] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
        jsonResponse({ detail: 'boom' }, 500),
      )
      renderTimeline()
      await answer(0, populated())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await waitFor(() => expect(onError).toHaveBeenCalledWith(expect.any(String)))
      expect(screen.queryByRole('note', { name: '保存結果を表示中' })).not.toBeInTheDocument()
      expect(harness.calls).toHaveLength(1)
      expect(screen.getByRole('button', { name: '結果つきメモ' })).toHaveAttribute('aria-pressed', 'false')
    })
  })

  it('URL が読めない条件に変わったら、保存ボタンは無効になる（直前の条件を保存し続けない）', async () => {
    setup()
    renderTimeline()
    await answer(0, populated())
    fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
    fireEvent.change(await screen.findByLabelText('運用メモ（必須）'), { target: { value: 'memo' } })
    const save = screen.getByRole('button', { name: 'スナップショットを保存' })
    await waitFor(() => expect(save).toBeEnabled())
    await act(async () => {
      window.history.replaceState(null, '', '/#/timeline?range=6h&vcenter_id=abc')
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    await screen.findByRole('alert')
    expect(save).toBeDisabled()
  })

  it('保存が 413（結果が大きすぎる）のときは、期間を狭めるよう案内する専用の文言を出す', async () => {
    onError.mockClear()
    setup()
    harness.extra.set('/api/incident-timeline/snapshots/manual', () => jsonResponse({ detail: '大きすぎ' }, 413))
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
    fireEvent.change(await screen.findByLabelText('運用メモ（必須）'), { target: { value: 'memo' } })
    const save = screen.getByRole('button', { name: 'スナップショットを保存' })
    await waitFor(() => expect(save).toBeEnabled())
    fireEvent.click(save)
    await waitFor(() => expect(onError).toHaveBeenCalledWith(expect.stringContaining('期間を狭めるか')))
    expect(within(investigationSteps()).getByRole('button', { name: /^4 記録して共有/ })).not.toHaveTextContent('（済み）')
  })

  it('バックエンドが返す形（graph_context の metric_key などが null）の一覧でも、一覧が表示される', async () => {
    setup({
      snapshots: [
        {
          snapshot_id: '00000000-0000-4000-8000-0000000000dd',
          from: '2026-03-22T00:00:00Z',
          to: '2026-03-22T02:00:00Z',
          operator_note: '実機の形',
          timestamp_utc: '2026-03-22T03:00:00Z',
          build_request_payload: { from: '2026-03-22T00:00:00Z', to: '2026-03-22T02:00:00Z', vcenter_id: null },
          snapshot_kind: 'manual',
          trigger_id: null,
          trigger_evidence: null,
          graph_context: {
            metric_key: null,
            chart_event_type: null,
            marker_timestamp_utc: '2026-03-22T03:00:00Z',
            vcenter_id: null,
            captured_range: { from: '2026-03-22T00:00:00Z', to: '2026-03-22T02:00:00Z' },
          },
          has_result: false,
          view_request: null,
          created_at: '2026-03-22T03:00:01Z',
        },
      ],
    })
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
    expect(await screen.findByRole('button', { name: '実機の形' })).toBeInTheDocument()
    expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
  })

  it('一覧の応答が想定の形でないときは、zod の生の JSON ではなく短い文言を出し、「読み込み中…」のままにしない', async () => {
    onError.mockClear()
    setup({ snapshots: [{ snapshot_id: 'bad' }] })
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
    await waitFor(() => expect(onError).toHaveBeenCalled())
    const message = String(onError.mock.calls[0][0])
    expect(message).toContain('スナップショットの一覧を読み込めませんでした')
    expect(message).not.toContain('"path"')
    expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
    expect(screen.getByText(/一覧を読み込めませんでした/)).toBeInTheDocument()
  })

  it('旧画面の「タイムラインを生成」ボタンは無い', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    expect(screen.queryByText('タイムラインを生成')).not.toBeInTheDocument()
  })

  it('読み込んだ期間（開始〜終了とタイムゾーン）を常に出す', async () => {
    setup()
    renderTimeline()
    expect(screen.queryByText(/読み込んだ期間/)).not.toBeInTheDocument()
    await answer(0)
    const line = await screen.findByText(/読み込んだ期間/)
    expect(line).toHaveTextContent('（UTC）')
    expect(line.textContent).toMatch(/～/)
  })

  it('一覧に無い vCenter の ID は「すべて」と見せず、不明な vCenter として選択肢に出す', async () => {
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC}`)
    setup({ vcenters: [] })
    renderTimeline()
    await answer(0, emptyViewResponse())
    const select = screen.getByLabelText('vCenter') as HTMLSelectElement
    await waitFor(() => expect(select.value).toBe(VC))
    expect(within(select).getByRole('option', { name: /不明な vCenter/ })).toBeInTheDocument()
  })

  it('URL の vcenter_id が UUID でなければ読み込まず理由を出し、URL はそのまま', async () => {
    window.history.replaceState(null, '', '/#/timeline?range=6h&vcenter_id=abc')
    setup()
    renderTimeline()
    expect(await screen.findByRole('alert')).toHaveTextContent('UUID')
    expect(harness.calls).toHaveLength(0)
    expect(window.location.hash).toBe('#/timeline?range=6h&vcenter_id=abc')
  })

  it('逆順の期間の URL は理由を出し、「直近 1 時間」に黙って置き換えない', async () => {
    const hash = '#/timeline?from=2026-03-22T02:00:00Z&to=2026-03-22T01:00:00Z'
    window.history.replaceState(null, '', `/${hash}`)
    setup()
    renderTimeline()
    expect(await screen.findByRole('alert')).toHaveTextContent('開始')
    expect(harness.calls).toHaveLength(0)
    expect(window.location.hash).toBe(hash)
  })

  it('入力しただけで「この期間にする」を押していない期間も、下書きの知らせの変わる内容に出す', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByLabelText('開始日').closest('details')!.querySelector('summary')!)
    // 開始時刻だけを入力する（開始日は今の期間の日付のまま）。
    const fromDate = (screen.getByLabelText('開始日') as HTMLInputElement).value
    fireEvent.change(screen.getByLabelText('開始時刻'), { target: { value: '00:05' } })
    const draft = screen.getByRole('group', { name: '読み込んでいない条件の変更' })
    expect(within(draft).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      expect.stringMatching(new RegExp(`^期間: 直近 1 時間 → 入力中の期間（${fromDate} 00:05 〜 \\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}）$`)),
    ])
    loadDraft()
    await answer(1, emptyViewResponse())
    expect(harness.calls[1].body.from).toBe(`${fromDate}T00:05:00.000Z`)
  })

  it('拡大中に期間を入力しただけでも、「下書きの期間で読み込むと、拡大は外れます。」を出す', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
    chart.focus()
    fireEvent.keyDown(chart, { key: 'ArrowRight' })
    fireEvent.keyDown(chart, { key: 'Enter' })
    await answer(1)
    fireEvent.click(screen.getByLabelText('開始日').closest('details')!.querySelector('summary')!)
    fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '23:59' } })
    expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent('下書きの期間で読み込むと、拡大は外れます。')
  })

  it('入力中の期間は、vCenter の変更と一緒に下書きの知らせに並べる', async () => {
    setup({ vcenters: [{ id: VC, name: 'vc-main' }] })
    renderTimeline()
    await answer(0, emptyViewResponse())
    await screen.findByRole('option', { name: 'vc-main' })
    fireEvent.change(screen.getByLabelText('vCenter'), { target: { value: VC } })
    fireEvent.click(screen.getByLabelText('開始日').closest('details')!.querySelector('summary')!)
    fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '23:59' } })
    const lines = within(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).getAllByRole('listitem').map((li) => li.textContent)
    expect(lines).toHaveLength(2)
    expect(lines[0]).toMatch(/^期間: 直近 1 時間 → 入力中の期間（.* 〜 \d{4}-\d{2}-\d{2} 23:59）$/)
    expect(lines[1]).toBe('vCenter: すべて → vc-main')
  })

  it('期間の入力欄は「この期間にする」で下書きに入れ、「この条件で読み込む」で読み込む（入力しただけでは読み込まない）', async () => {
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    const rangeDetails = screen.getByLabelText('開始日').closest('details')!
    expect(rangeDetails).not.toHaveAttribute('open')
    fireEvent.click(rangeDetails.querySelector('summary')!)
    expect(rangeDetails).toHaveAttribute('open')
    fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2026-03-20' } })
    fireEvent.change(screen.getByLabelText('開始時刻'), { target: { value: '10:00' } })
    fireEvent.change(screen.getByLabelText('終了日'), { target: { value: '2026-03-20' } })
    fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '11:00' } })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })
    expect(harness.calls).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'この期間にする' }))
    expect(harness.calls).toHaveLength(1)
    expect(screen.getByText('固定期間: 03/20 10:00 〜 11:00（1時間）', { selector: '.timeline-bar__range-label' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent(/期間: 直近 1 時間 → 固定期間 .*03\/20 10:00 〜 11:00/)
    loadDraft()
    await answer(1, emptyViewResponse())
    expect(harness.calls[1].body).toMatchObject({ from: '2026-03-20T10:00:00.000Z', to: '2026-03-20T11:00:59.000Z' })
    expect(window.location.hash).toContain('from=2026-03-20T10%3A00%3A00.000Z')
    expect(screen.getByText('固定期間: 03/20 10:00 〜 11:00（1時間）', { selector: '.timeline-bar__range-label' })).toBeInTheDocument()
  })

  it('期間のプリセットは下書きに入れて欄の期間を替え、「この条件で読み込む」で読み込む', async () => {
    vi.setSystemTime(new Date('2026-12-03T06:00:00Z'))
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())
    const preset = screen.getByRole('button', { name: '直近 6 時間' })
    expect(preset).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(preset)
    // 開いた直後でも下書きにする（13 章の決定 3）。
    expect(harness.calls).toHaveLength(1)
    expect(preset).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('直近 6 時間: 12/03 00:00 〜 06:00', { selector: '.timeline-bar__range-label' })).toBeInTheDocument()
    const draft = screen.getByRole('group', { name: '読み込んでいない条件の変更' })
    expect(draft).toHaveTextContent('条件を変えています。まだ読み込んでいません。')
    expect(within(draft).getByText('期間: 直近 1 時間 → 直近 6 時間')).toBeVisible()
    // 調査の跡が無いので、要確認の文は添えない。
    expect(draft).not.toHaveTextContent('要確認')
    expect(window.location.hash).toBe('#/timeline?range=1h')
    loadDraft()
    expect(harness.calls).toHaveLength(2)
    const { from, to } = harness.calls[1].body
    expect(Date.parse(String(to)) - Date.parse(String(from))).toBe(6 * 3_600_000)
    expect(screen.queryByRole('group', { name: '読み込んでいない条件の変更' })).not.toBeInTheDocument()
    await answer(1, emptyViewResponse())
    expect(preset).toHaveAttribute('aria-pressed', 'true')
  })

  it('プリセット変更の各描画で期間名と開始・終了が同じ期間を表す', async () => {
    vi.setSystemTime(new Date('2026-12-03T06:00:00Z'))
    setup()
    const displayedRanges = new Set<string | null | undefined>()
    render(
      <ThemeProvider>
        <TimeZoneProvider>
          <Profiler id="TimelinePanel" onRender={() => {
            displayedRanges.add(document.querySelector('.timeline-bar__range-label')?.textContent)
          }}>
            <TimelinePanel onError={onError} />
          </Profiler>
        </TimeZoneProvider>
      </ThemeProvider>,
    )
    await answer(0, emptyViewResponse())
    fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
    loadDraft()
    await answer(1, emptyViewResponse())
    expect(displayedRanges).toEqual(new Set([
      '直近 1 時間: 12/03 05:00 〜 06:00',
      '直近 6 時間: 12/03 00:00 〜 06:00',
    ]))
  })

  it('調査条件を 2 段に並べ、固定期間ではどのプリセットも選択表示にしない', async () => {
    window.history.replaceState(null, '', '/#/timeline?from=2026-12-02T22:00:00Z&to=2026-12-03T06:00:00Z&anchor=2026-12-03T02:00:00Z')
    setup()
    renderTimeline()
    await answer(0, emptyViewResponse())

    const presets = screen.getByRole('group', { name: '期間のプリセット' })
    const period = presets.parentElement!
    const filters = period.nextElementSibling!
    expect(within(period).getByText('固定期間: 12/02 22:00 〜 06:00（8時間）')).toBeInTheDocument()
    expect(within(period).getByText('期間を指定', { selector: 'summary span' }).closest('summary')).toHaveTextContent(/^期間を指定$/)
    const filterControls = within(filters)
    expect(filterControls.getByLabelText('vCenter')).toBeInTheDocument()
    expect(filterControls.getByLabelText('対象（ホスト・VM 名）')).toBeInTheDocument()
    expect(filterControls.getByRole('group', { name: '種別' })).toBeInTheDocument()
    expect(filterControls.getByText('詳細設定').closest('details')).not.toHaveAttribute('open')

    fireEvent.click(within(presets).getByRole('button', { name: '起点の前後 6 時間' }))
    loadDraft()
    await answer(1, emptyViewResponse())
    expect(within(period).getByText('固定期間: 12/02 20:00 〜 08:00（12時間）')).toBeInTheDocument()
    for (const button of within(presets).getAllByRole('button')) {
      expect(button).not.toHaveAttribute('aria-pressed', 'true')
      expect(button).toHaveClass('btn--gray')
      expect(button).not.toHaveClass('btn--filled')
    }
  })

  it('429 は「短時間に操作が多すぎます」と出し、自動では再試行しない', async () => {
    setup()
    renderTimeline()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: 'Too many requests' }, 429))
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('短時間に操作が多すぎます')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(12_000)
    })
    expect(harness.calls).toHaveLength(1)
  })

  it('件数の推移グラフは application ロールで、操作方法の説明（aria-describedby）を持つ', async () => {
    setup()
    renderTimeline()
    await answer(0)
    const chart = await screen.findByRole('application', { name: '件数の推移グラフ' })
    const helpId = chart.getAttribute('aria-describedby')!
    expect(document.getElementById(helpId)).toHaveTextContent('矢印')
    expect(chart).toHaveAttribute('tabindex', '0')
  })

  it('バケットの数が減る応答に差し替わっても、キーボードの選択が残って描画が落ちない（End → Enter の後）', async () => {
    setup()
    renderTimeline()
    const many = Array.from({ length: 72 }, (_, i) =>
      bucket(new Date(Date.parse('2026-03-22T00:00:00Z') + i * 300_000).toISOString(), 1, 0),
    )
    await answer(0, populated({ bucket_seconds: 300, to_utc: '2026-03-22T06:00:00Z', overview: many }))
    const chart = await screen.findByRole('application', { name: '件数の推移グラフ' })
    chart.focus()
    fireEvent.keyDown(chart, { key: 'End' })
    fireEvent.keyDown(chart, { key: 'Enter' }) // 最後の 5 分間に絞る
    const fewer = Array.from({ length: 60 }, (_, i) =>
      bucket(new Date(Date.parse('2026-03-22T05:55:00Z') + i * 5_000).toISOString(), 0, 0),
    )
    await answer(
      1,
      populated({ bucket_seconds: 5, from_utc: '2026-03-22T05:55:00Z', to_utc: '2026-03-22T06:00:00Z', overview: fewer }),
    )
    // 添字 71 は存在しない。例外にならず、選択は解除されている
    const after = await screen.findByRole('application', { name: '件数の推移グラフ' })
    expect(after.querySelector('.timeline-overview__announce')).toHaveTextContent('')
    expect(document.querySelector('.recharts-reference-area')).toBeNull()
    // 続けて矢印キーで選び直せる（先頭の棒から）
    fireEvent.keyDown(after, { key: 'ArrowRight' })
    expect(after.querySelector('.timeline-overview__announce')).toHaveTextContent('Enter で期間をこの範囲に絞ります')
    fireEvent.keyDown(after, { key: 'Enter' })
    await answer(2)
    expect(harness.calls[2].body).toMatchObject({ from: '2026-03-22T05:55:00.000Z', to: '2026-03-22T05:55:05.000Z' })
  })

  // ---- メトリクスの超過区間とエラーログ -------------------------------------------------

  const METRIC_TITLE = /CPU 使用率がしきい値（80%）を超過/
  const LOG_TITLE = /vmkernel/

  function bucketFull(start: string, extra: Partial<ReturnType<typeof bucket>> = {}) {
    return { ...bucket(start), ...extra }
  }

  /** イベント 1 行・メトリクス 1 行・ログ 1 行。 */
  function withMetricsAndLogs(overrides: Record<string, unknown> = {}) {
    const items = [
      {
        ...METRIC_ITEM_EXAMPLE,
      },
      {
        ...LOG_ITEM_EXAMPLE,
      },
      populated().items[0],
    ]
    return populated({
      items,
      total_items: 3,
      overview: [
        bucketFull('2026-03-22T00:00:00Z', { event_total: 1, metric_breach: 1 }),
        bucketFull('2026-03-22T00:20:00Z', { metric_breach: 2, log_error: 3 }),
        bucketFull('2026-03-22T00:40:00Z', { log_error: 5000 }),
      ],
      highlights: { first_signal: items[0], top_entities: [], new_event_types: [] },
      ...overrides,
    })
  }

  const openRow = async (name: RegExp) => {
    fireEvent.click(await rowButton(name))
    return screen.getByRole('region', { name: new RegExp(`${name.source} の詳細`) })
  }

  describe('条件バー: 種別としきい値', () => {
    it('種別は「イベント」「アラート」「メトリクス」「ログ」の 4 つで、既定はすべて選ばれていて URL に出ない', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      for (const name of ['イベント', 'アラート', 'メトリクス', 'ログ']) {
        expect(screen.getByLabelText(name)).toBeChecked()
      }
      expect(harness.calls[0].body.sources).toEqual(['event', 'alert', 'metric', 'log'])
      expect(window.location.hash).toBe('#/timeline?range=1h')
    })

    it('メトリクスとログの切り替えは要求の本文と URL に反映される', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByLabelText('ログ'))
      loadDraft()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body.sources).toEqual(['event', 'alert', 'metric'])
      expect(window.location.hash).toBe('#/timeline?range=1h&sources=event%2Calert%2Cmetric')
    })

    it('URL の種別から復元する', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&sources=metric,log')
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      expect(screen.getByLabelText('イベント')).not.toBeChecked()
      expect(screen.getByLabelText('メトリクス')).toBeChecked()
      expect(screen.getByLabelText('ログ')).toBeChecked()
    })

    it('詳細設定に CPU・メモリのしきい値（既定 80・85）があり、ディスクとネットワークの欄は無い', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      const details = screen.getByText('詳細設定').closest('details')!
      expect(within(details).getByLabelText('CPU 使用率のしきい値（%）')).toHaveValue(80)
      expect(within(details).getByLabelText('メモリ使用率のしきい値（%）')).toHaveValue(85)
      expect(within(details).queryByLabelText(/ディスク/)).not.toBeInTheDocument()
      expect(within(details).queryByLabelText(/ネットワーク/)).not.toBeInTheDocument()
      expect(details).toHaveTextContent('ディスクとネットワークは対象外')
    })

    it('しきい値は Enter かフォーカスを外したときに確定し、要求の本文と URL に反映される（既定のときは URL に出ない）', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      const cpu = screen.getByLabelText('CPU 使用率のしきい値（%）')
      fireEvent.change(cpu, { target: { value: '9' } })
      fireEvent.change(cpu, { target: { value: '90' } })
      expect(harness.calls).toHaveLength(1) // 入力途中では読み込まない
      fireEvent.keyDown(cpu, { key: 'Enter' })
      expect(harness.calls).toHaveLength(1) // 確定しても下書きに入るだけ
      loadDraft()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ metric_threshold_cpu_pct: 90, metric_threshold_memory_pct: 85 })
      expect(window.location.hash).toBe('#/timeline?range=1h&cpu_threshold=90')
      const memory = screen.getByLabelText('メモリ使用率のしきい値（%）')
      fireEvent.change(memory, { target: { value: '70.5' } })
      fireEvent.blur(memory)
      loadDraft()
      await answer(2, emptyViewResponse())
      expect(harness.calls[2].body).toMatchObject({ metric_threshold_cpu_pct: 90, metric_threshold_memory_pct: 70.5 })
      fireEvent.change(cpu, { target: { value: '80' } })
      fireEvent.blur(cpu)
      loadDraft()
      await answer(3, emptyViewResponse())
      expect(window.location.hash).toBe('#/timeline?range=1h&memory_threshold=70.5')
    })

    it.each([
      ['abc', ''], // type=number は数値でない文字を空にする
      ['', ''],
      ['150', '0〜100'],
      ['-1', '0〜100'],
    ])('しきい値に %s を入れて確定すると、読み込まずに理由を示す', async (value, reason) => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      const cpu = screen.getByLabelText('CPU 使用率のしきい値（%）')
      fireEvent.change(cpu, { target: { value } })
      fireEvent.blur(cpu)
      const alert = await screen.findByText(/CPU 使用率のしきい値は/)
      expect(alert).toHaveTextContent(reason || '0〜100 の数値')
      expect(cpu).toHaveAttribute('aria-invalid', 'true')
      expect(harness.calls).toHaveLength(1)
      // 直すと理由は消え、確定できる
      fireEvent.change(cpu, { target: { value: '88' } })
      expect(screen.queryByText(/CPU 使用率のしきい値は/)).not.toBeInTheDocument()
      fireEvent.keyDown(cpu, { key: 'Enter' })
      loadDraft()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body.metric_threshold_cpu_pct).toBe(88)
    })

    it('詳細設定の要約のしきい値は、小数 2 桁まで・末尾の 0 を書かない規則で書く', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&cpu_threshold=80.123&memory_threshold=70.5')
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      const summary = screen.getByText('詳細設定').closest('summary')!
      expect(summary).toHaveTextContent('CPU 80.12%・メモリ 70.5%')
    })

    it('URL のしきい値を復元して欄に出す', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&memory_threshold=60')
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      expect(screen.getByLabelText('メモリ使用率のしきい値（%）')).toHaveValue(60)
      expect(harness.calls[0].body.metric_threshold_memory_pct).toBe(60)
    })
  })

  describe('メトリクスの超過区間の行', () => {
    it('種別・レベル（文字）・対象・タイトルと、区間（から〜まで）・継続時間・ピーク・しきい値・サンプル数を行の中で読める', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      expect(within(row).getByText('メトリクス')).toBeInTheDocument()
      expect(within(row).getByText('警告')).toBeInTheDocument()
      expect(within(row).getByText('esx01')).toBeInTheDocument()
      const interval = row.querySelector('.timeline-row__interval')!
      expect(interval).toHaveTextContent(/12:05:00.* から .*12:15:00.* まで（継続 10 分）/)
      const peak = row.querySelector('.timeline-row__peak')!
      expect(peak).toHaveTextContent(/ピーク 92\.5%（.*12:10:00.*）/)
      expect(peak).toHaveTextContent('しきい値 80%')
      expect(peak).toHaveTextContent('サンプル 3 件')
      // 構造化した値があるときは、detail をそのまま重ねて出さない
      expect(row).not.toHaveTextContent('ピーク 92.5%、サンプル 3 件')
    })

    it('ピークの時刻は設定したタイムゾーンで表示する', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      expect(row.querySelector('.timeline-row__peak')).toHaveTextContent(/9:10:00/)
      expect(row.querySelector('.timeline-row__interval')).toHaveTextContent(/9:05:00.* から .*9:15:00/)
    })

    it('end_utc が無い単発のサンプルは「単発」と分かる表示にする（継続時間は出さない）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ items: [{ ...METRIC_ITEM_EXAMPLE, end_utc: null }], total_items: 1 }))
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      const interval = row.querySelector('.timeline-row__interval')!
      expect(interval).toHaveTextContent('単発')
      expect(interval).not.toHaveTextContent('継続')
      expect(interval).not.toHaveTextContent('から')
    })

    it('continues_from_before が真なら「期間の開始前から」と書き、継続時間は「N 分以上」にする', async () => {
      setup()
      renderTimeline()
      const item = { ...METRIC_ITEM_EXAMPLE, ref: { ...METRIC_ITEM_EXAMPLE.ref, continues_from_before: true } }
      await answer(0, withMetricsAndLogs({ items: [item], total_items: 1 }))
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      expect(row.querySelector('.timeline-row__interval')).toHaveTextContent(/期間の開始前から .*12:15:00.* まで（継続 10 分以上）/)
    })

    it('continues_after が真なら、終わりを言い切らず「期間の終わりでも継続中」と書く。単発でも「単発」と言わない', async () => {
      setup()
      renderTimeline()
      const ref = { ...METRIC_ITEM_EXAMPLE.ref, continues_after: true }
      await answer(
        0,
        withMetricsAndLogs({
          items: [
            { ...METRIC_ITEM_EXAMPLE, ref },
            { ...METRIC_ITEM_EXAMPLE, id: 'metric:2', end_utc: null, title: '単発の続き', ref },
          ],
          total_items: 2,
        }),
      )
      const long = (await rowButton(METRIC_TITLE)).closest('li')!.querySelector('.timeline-row__interval')!
      expect(long).toHaveTextContent('期間の終わり（')
      expect(long).toHaveTextContent('でも継続中。継続 10 分以上）')
      expect(long).not.toHaveTextContent('まで')
      const single = (await rowButton(/単発の続き/)).closest('li')!.querySelector('.timeline-row__interval')!
      expect(single).toHaveTextContent('期間の終わりでも継続中')
      expect(single).not.toHaveTextContent('単発（')
    })

    it('数値は小数 2 桁まで・末尾の 0 を書かない規則で表示する', async () => {
      setup()
      renderTimeline()
      const ref = { ...METRIC_ITEM_EXAMPLE.ref, peak_value: 82.55, threshold_pct: 82.5 }
      await answer(0, withMetricsAndLogs({ items: [{ ...METRIC_ITEM_EXAMPLE, ref }], total_items: 1 }))
      const peak = (await rowButton(METRIC_TITLE)).closest('li')!.querySelector('.timeline-row__peak')!
      expect(peak).toHaveTextContent('ピーク 82.55%')
      expect(peak).toHaveTextContent('しきい値 82.5%')
    })

    it('期間の端で続いていなければ、その表示は出さない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      await rowButton(METRIC_TITLE)
      expect(document.body).not.toHaveTextContent('期間の開始前から')
      expect(document.body).not.toHaveTextContent('でも継続中')
    })

    it('構造化した値（ref の追加項目）が無い応答では detail をそのまま出し、しきい値などは出さない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ items: [METRIC_ITEM_LEGACY_EXAMPLE], total_items: 1 }))
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      expect(within(row).getByText('ピーク 92.5%、サンプル 3 件')).toBeInTheDocument()
      expect(row.querySelector('.timeline-row__peak')).toBeNull()
      expect(row).not.toHaveTextContent(/しきい値 \d/)
      // 区間は timestamp / end_utc から出せる
      expect(row.querySelector('.timeline-row__interval')).toHaveTextContent('継続 10 分')
    })

    it('区間の表示は狭い幅でも折り返せる（折り返し可能なクラスで包む）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      expect(row.querySelector('.timeline-row__interval')).toBeInTheDocument()
      expect(row.querySelector('.timeline-row__summary')).toBeInTheDocument()
    })

    it('操作は「この対象で絞る」「ここを起点にする」「イベント」「グラフ」。ログで開く・ガイドは出さない', async () => {
      setup()
      renderTimeline({ onOpenInMetrics: vi.fn() })
      await answer(0, withMetricsAndLogs())
      const region = await openRow(METRIC_TITLE)
      expect(within(region).getByRole('button', { name: 'この対象で絞る' })).toBeInTheDocument()
      expect(within(region).getByRole('button', { name: 'ここを起点にする' })).toBeInTheDocument()
      expect(within(region).getByRole('link', { name: 'イベント' })).toBeInTheDocument()
      expect(within(region).getByRole('button', { name: 'グラフ' })).toBeInTheDocument()
      expect(within(region).queryByRole('link', { name: 'ログで開く' })).not.toBeInTheDocument()
      expect(region.querySelector('.timeline-guide')).toBeNull()
    })

    it('「グラフ」は区間の開始の 30 分前から終了の 30 分後まで、指標、ピークの時刻の縦線を渡す', async () => {
      const onOpen = vi.fn()
      setup()
      renderTimeline({ onOpenInMetrics: onOpen })
      await answer(0, withMetricsAndLogs())
      const region = await openRow(METRIC_TITLE)
      fireEvent.click(within(region).getByRole('button', { name: 'グラフ' }))
      expect(onOpen).toHaveBeenLastCalledWith({
        from: '2026-03-21T23:35:00.000Z',
        to: '2026-03-22T00:45:00.000Z',
        vcenterId: VC,
        markerUtc: '2026-03-22T00:10:00.000Z',
        metricKey: 'host.cpu.usage_pct',
      })
    })

    it('展開すると、指標・しきい値・ピーク・サンプル数・区間の長さを出す', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const region = await openRow(METRIC_TITLE)
      expect(region).toHaveTextContent('host.cpu.usage_pct')
      expect(region).toHaveTextContent('80%')
      expect(region).toHaveTextContent('92.5%')
      expect(region).toHaveTextContent('3 件')
      expect(region).toHaveTextContent('10 分')
    })

    it('「この対象で絞る」は対象と vCenter を条件に入れる', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const region = await openRow(METRIC_TITLE)
      fireEvent.click(within(region).getByRole('button', { name: 'この対象で絞る' }))
      loadDraft()
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ entity: 'esx01', vcenter_id: VC })
    })
  })

  describe('エラーログの行', () => {
    it('種別・レベル（文字）・出どころ（タイトル）・メッセージの抜粋・まとめた件数（×N と最後の時刻）を出す', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const row = (await rowButton(LOG_TITLE)).closest('li')!
      expect(within(row).getByText('ログ', { selector: '.timeline-row__kind' })).toBeInTheDocument()
      expect(within(row).getByText('警告')).toBeInTheDocument()
      expect(within(row).getByText(/×2（最後 .*1:01:00/)).toBeInTheDocument()
      expect(within(row).getByText('vmhba0: timeout retrying command')).toBeInTheDocument()
    })

    it('タイトルが対象名で始まるときは、行の中ではログの種類だけを出す（ホスト名を 2 回出さない）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const row = (await rowButton(LOG_TITLE)).closest('li')!
      expect(row.querySelector('.timeline-row__entity')).toHaveTextContent('esx01.example.com')
      expect(row.querySelector('.timeline-row__title')?.textContent).toBe('vmkernel')
      expect(row.textContent!.match(/esx01\.example\.com/g)).toHaveLength(1)
      // 詳細領域の名前は、省かない完全なタイトル
      fireEvent.click(row.querySelector('button')!)
      expect(screen.getByRole('region', { name: 'esx01.example.com vmkernel の詳細' })).toBeInTheDocument()
    })

    it('タイトルが対象名で始まらないときは、タイトルをそのまま出す', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ items: [{ ...LOG_ITEM_EXAMPLE, title: 'other-host syslog' }], total_items: 1 }))
      const row = (await rowButton(/syslog/)).closest('li')!
      expect(row.querySelector('.timeline-row__title')?.textContent).toBe('other-host syslog')
    })

    it('開くとメッセージの全文を等幅・改行を保って出す', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const region = await openRow(LOG_TITLE)
      const message = region.querySelector('pre.timeline-row__log-message')!
      expect(message.textContent).toBe('vmhba0: timeout\n  retrying command')
      expect(region).toHaveTextContent('2 件')
    })

    it('1000 文字で切られたメッセージには、切れている旨を出す', async () => {
      setup()
      renderTimeline()
      const long = `${'a'.repeat(999)}…`
      await answer(0, withMetricsAndLogs({ items: [{ ...LOG_ITEM_EXAMPLE, detail: long }], total_items: 1 }))
      const region = await openRow(LOG_TITLE)
      expect(region).toHaveTextContent('1000 文字で切っています')
    })

    it('短いメッセージには、切れている旨を出さない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const region = await openRow(LOG_TITLE)
      expect(region).not.toHaveTextContent('1000 文字')
    })

    it('操作は「この対象で絞る」「ここを起点にする」「イベント」「ログで開く」。グラフ・ガイドは出さない', async () => {
      setup()
      renderTimeline({ onOpenInMetrics: vi.fn() })
      await answer(0, withMetricsAndLogs())
      const region = await openRow(LOG_TITLE)
      expect(within(region).getByRole('button', { name: 'この対象で絞る' })).toBeInTheDocument()
      expect(within(region).getByRole('button', { name: 'ここを起点にする' })).toBeInTheDocument()
      expect(within(region).getByRole('link', { name: 'イベント' })).toBeInTheDocument()
      expect(within(region).queryByRole('button', { name: 'グラフ' })).not.toBeInTheDocument()
      expect(region.querySelector('.timeline-guide')).toBeNull()
    })

    it('「ログで開く」は最初の時刻の 5 分前から最後の時刻の 5 分後までと vCenter を渡す（ホスト・種類は渡せない）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const region = await openRow(LOG_TITLE)
      const href = within(region).getByRole('link', { name: 'ログで開く' }).getAttribute('href')!
      expect(href.startsWith('#/logs?')).toBe(true)
      const params = new URLSearchParams(href.split('?')[1])
      expect(params.get('vcenter_id')).toBe(VC)
      expect(params.get('from')).toBe('2026-03-22T00:55:00.000Z')
      expect(params.get('to')).toBe('2026-03-22T01:06:00.000Z')
      expect([...params.keys()].sort()).toEqual(['from', 'to', 'vcenter_id'])
    })

    it('イベント行では今までどおりガイドとログで開くが出る', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const region = await openRow(/VmPoweredOffEvent/)
      expect(within(region).getByRole('link', { name: 'ログで開く' })).toBeInTheDocument()
    })
  })

  describe('省かれた種別の知らせ', () => {
    it('省いていなければ知らせを出さない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      await rowButton(LOG_TITLE)
      expect(screen.queryByRole('note')).not.toBeInTheDocument()
    })

    it('ログを省いたときは、一覧から省いたこと・件数はグラフにあること・対処を伝える', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ omitted_sources: [{ source: 'log', reason: 'too_many_rows' }] }))
      const note = await screen.findByRole('note')
      expect(note).toHaveTextContent('ログは件数が多すぎるため、一覧から省いています（件数は「件数の推移」に出ています）')
      expect(note).toHaveTextContent('期間を短くするか、対象を絞ってください')
    })

    it('メトリクスを省いたときは、グラフにも出ていないと分かる文にする', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ omitted_sources: [{ source: 'metric', reason: 'too_many_rows' }] }))
      const note = await screen.findByRole('note')
      expect(note).toHaveTextContent('メトリクスの超過区間は件数が多すぎるため')
      expect(note).toHaveTextContent('グラフにも出ていません')
      expect(note).toHaveTextContent('しきい値を上げるか、期間を短くするか、対象を絞ってください')
    })

    it('両方省いたときは 1 種別 1 文で並べ、truncated の知らせとも並べて読める', async () => {
      setup()
      renderTimeline()
      await answer(
        0,
        withMetricsAndLogs({
          truncated: true,
          total_items: 1500,
          omitted_sources: [
            { source: 'metric', reason: 'too_many_rows' },
            { source: 'log', reason: 'too_many_rows' },
          ],
        }),
      )
      await rowButton(LOG_TITLE)
      fireEvent.click(screen.getByRole('button', { name: '詳しく' }))
      const notes = screen.getAllByRole('note')
      expect(notes).toHaveLength(3)
      expect(notes[0]).toHaveTextContent('1500 件中 3 件を表示しています')
      expect(notes[1]).toHaveTextContent('メトリクスの超過区間')
      expect(notes[2]).toHaveTextContent('ログは件数')
      // 同じ入れ物（リスト）にまとまっていて、続けて読める
      expect(notes[0].parentElement).toBe(notes[2].parentElement)
    })

    it('省いたため一覧が空でも、知らせを出し「出来事はありません」とは言わない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ items: [], total_items: 0, omitted_sources: [{ source: 'log', reason: 'too_many_rows' }] }))
      expect(await screen.findByRole('note')).toHaveTextContent('ログは件数が多すぎる')
      expect(screen.queryByText('この期間に出来事はありません。')).not.toBeInTheDocument()
      // 期間を広げると件数がさらに増えるので、広げるボタンは出さず、短くする・絞る案内だけにする
      expect(within(screen.getByRole('region', { name: '出来事の一覧' })).queryByRole('button', { name: '期間を広げる' })).not.toBeInTheDocument()
      expect(screen.getByText(/期間を短くするか、対象を絞ってください/, { selector: '.table-empty' })).toBeInTheDocument()
    })

    it('省いていないときの空の一覧には、今までどおり「期間を広げる」が出る', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      expect(within(await screen.findByRole('region', { name: '出来事の一覧' })).getByRole('button', { name: '期間を広げる' })).toBeInTheDocument()
    })

    it('状態の欄は、省いた種別を「（ログは省いています）」と添える（読み上げも同じ）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ omitted_sources: [{ source: 'log', reason: 'too_many_rows' }] }))
      await waitFor(() =>
        expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています（ログは省いています）。'),
      )
    })

    it('状態の欄: 両方省いたときは省いた順に並べ、truncated とも矛盾しない', async () => {
      setup()
      renderTimeline()
      await answer(
        0,
        withMetricsAndLogs({
          truncated: true,
          total_items: 1500,
          omitted_sources: [
            { source: 'metric', reason: 'too_many_rows' },
            { source: 'log', reason: 'too_many_rows' },
          ],
        }),
      )
      await waitFor(() =>
        expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent(
          '1500 件中 3 件の出来事を表示しています（メトリクス・ログは省いています）。',
        ),
      )
    })

    it('省いていなければ、状態の欄に「省いています」とは書かない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      await waitFor(() => expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています。'))
      expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).not.toHaveTextContent('省いています')
    })
  })

  describe('件数の推移: メトリクス超過とエラーログ', () => {
    const legendTexts = () => [...document.querySelectorAll('.recharts-legend-item-text')].map((e) => e.textContent)

    const rectsOf = (name: string) =>
      [...document.querySelectorAll('.recharts-bar-rectangle path')].filter((r) => r.getAttribute('name')?.includes(name))

    it('エラーログは「件・右の軸」と凡例で伝える。メトリクス超過は凡例ではなく、積み上げの下の帯として説明する', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      await screen.findByRole('application', { name: /件数の推移グラフ/ })
      expect(legendTexts()).toContain('エラーログ（件・右の軸）')
      expect(legendTexts().join()).not.toContain('メトリクス超過')
      const band = document.querySelector('.timeline-overview__band')!
      expect(band).toBeInTheDocument()
      expect(band).toHaveTextContent('メトリクス超過')
      expect(band).toHaveTextContent('かかる超過区間が多い')
    })

    it('メトリクス超過は積み上げに入れない（棒の高さが「出来事 + 区間数」の和にならない）。帯は濃いほど区間が多い', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      await screen.findByRole('application', { name: /件数の推移グラフ/ })
      // 積み上げの棒にメトリクスの系列は無く、帯に区間のある時間帯（3 本中 2 本）だけが描かれる
      const bandRects = rectsOf('メトリクス超過')
      const heights = bandRects.map((r) => Number(r.getAttribute('height')))
      expect(heights.filter((h) => h > 0)).toHaveLength(2)
      const stacked = document.querySelector('.timeline-overview__chart .recharts-wrapper')!
      expect(stacked.querySelectorAll('.recharts-bar-rectangle path[name="メトリクス超過"]').length).toBeLessThanOrEqual(3)
      const opacities = bandRects.map((r) => Number(r.getAttribute('fill-opacity') ?? '1')).filter((_, i) => heights[i] > 0)
      // 1 区間の時間帯より 2 区間の時間帯のほうが濃い
      expect(Math.max(...opacities)).toBeGreaterThan(Math.min(...opacities))
    })

    it('ログは積み上げに入れず、右の軸の折れ線にする（桁違いに多くても、ほかの種別の棒が潰れない）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      await screen.findByRole('application', { name: /件数の推移グラフ/ })
      expect(document.querySelectorAll('.recharts-line').length).toBe(1)
      const axes = [...document.querySelectorAll('.recharts-yAxis')]
      expect(axes.some((a) => a.querySelector('line')?.getAttribute('orientation') === 'right')).toBe(true)
      expect(rectsOf('エラーログ')).toHaveLength(0)
      // 積み上げの棒（イベント）の高さは、ログの 5000 件に引きずられない
      const events = [...document.querySelectorAll('.recharts-bar-rectangle path')].filter(
        (r) => !r.getAttribute('name')?.includes('メトリクス'),
      )
      expect(Math.max(...events.map((r) => Number(r.getAttribute('height'))))).toBeGreaterThan(45)
    })

    it('ログもメトリクスも無ければ、折れ線も帯も出さない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await screen.findByRole('application', { name: /件数の推移グラフ/ })
      expect(document.querySelectorAll('.recharts-line').length).toBe(0)
      expect(document.querySelector('.timeline-overview__band')).toBeNull()
      expect(legendTexts().join()).not.toContain('エラーログ')
    })

    it('メトリクスを省いたときは、overview に値があっても帯を出さない（ログは出す）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ omitted_sources: [{ source: 'metric', reason: 'too_many_rows' }] }))
      await screen.findByRole('application', { name: /件数の推移グラフ/ })
      expect(document.querySelector('.timeline-overview__band')).toBeNull()
      expect(legendTexts().join()).toContain('エラーログ')
    })

    it('ログだけを省いたときも、件数は件数の推移に出す（帯も出す）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs({ omitted_sources: [{ source: 'log', reason: 'too_many_rows' }] }))
      await screen.findByRole('application', { name: /件数の推移グラフ/ })
      expect(legendTexts().join()).toContain('エラーログ')
      expect(document.querySelector('.timeline-overview__band')).toBeInTheDocument()
    })

    it('キーボード: 矢印・End・Enter で期間を絞れる（帯があっても今までどおり）', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const chart = await screen.findByRole('application', { name: '件数の推移グラフ' })
      chart.focus()
      fireEvent.keyDown(chart, { key: 'End' })
      fireEvent.keyDown(chart, { key: 'Enter' })
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ from: '2026-03-22T00:40:00.000Z', to: '2026-03-22T01:00:00.000Z' })
    })

    it('キーボードの案内は、メトリクス超過の区間の数を出来事の件数に足さない', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const chart = await screen.findByRole('application', { name: '件数の推移グラフ' })
      chart.focus()
      fireEvent.keyDown(chart, { key: 'ArrowRight' })
      // 先頭の棒: イベント 1・メトリクス超過 1 区間
      expect(chart.querySelector('.timeline-overview__announce')).toHaveTextContent('出来事 1 件')
      expect(chart.querySelector('.timeline-overview__announce')).toHaveTextContent('メトリクス超過 1 区間')
    })
  })

  describe('ハイライト: メトリクスとログ', () => {
    it('最初の兆候がメトリクスの行でも、種別とレベルを出し、クリックで一覧の該当行が開く', async () => {
      setup()
      renderTimeline()
      await answer(0, withMetricsAndLogs())
      const highlights = await screen.findByLabelText('期間全体の手掛かり')
      expect(within(highlights).getByText('メトリクス')).toBeInTheDocument()
      fireEvent.click(within(highlights).getByRole('button', { name: /^一覧の行へ移動.*CPU 使用率がしきい値/ }))
      const row = (await rowButton(METRIC_TITLE)).closest('li')!
      expect(row).toHaveClass('timeline-row--revealed')
      expect(row.querySelector('.timeline-row__summary')).toHaveAttribute('aria-expanded', 'true')
    })

    it('最初の兆候がログの行のとき、対象名がタイトルに含まれていれば重ねて出さない', async () => {
      setup()
      renderTimeline()
      const items = [LOG_ITEM_EXAMPLE]
      await answer(
        0,
        withMetricsAndLogs({ items, total_items: 1, highlights: { first_signal: items[0], top_entities: [], new_event_types: [] } }),
      )
      const signal = (await screen.findByRole('heading', { name: '最初の兆候' })).parentElement!
      expect(within(signal).getByText('esx01.example.com vmkernel', { exact: true })).toBeVisible()
      expect(within(signal).queryByText(/esx01.example.com \/ /)).not.toBeInTheDocument()
    })

    it('影響の大きい対象に FQDN や IP が入っても、そのまま出して対象で絞れる', async () => {
      setup()
      renderTimeline()
      await answer(
        0,
        withMetricsAndLogs({
          highlights: {
            first_signal: null,
            top_entities: [
              { entity_name: 'esx01.very-long-subdomain.example.co.jp', vcenter_id: VC, vcenter_name: 'vc-main', item_count: 12, first_seen_utc: '2026-03-22T00:10:00Z' },
              { entity_name: '192.168.100.200', vcenter_id: VC, vcenter_name: 'vc-main', item_count: 3, first_seen_utc: '2026-03-22T00:12:00Z' },
            ],
            new_event_types: [],
          },
        }),
      )
      const highlights = await screen.findByLabelText('期間全体の手掛かり')
      fireEvent.click(within(highlights).getByRole('button', { name: '192.168.100.200' }))
      await answer(1, emptyViewResponse())
      expect(harness.calls[1].body).toMatchObject({ entity: '192.168.100.200', vcenter_id: VC })
      expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
    })
  })

  describe('手掛かりの要約（Issue #544）', () => {
    const clueSummary = () => screen.getByRole('region', { name: '手掛かりの要約' })
    const withPatterns = () => {
      const data = populated()
      return {
        ...data,
        highlights: {
          ...data.highlights,
          detected_patterns: [DETECTED_PATTERN, { ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL', event_ids: [21] }],
          detected_patterns_total: 2,
        },
      }
    }

    it('読み込み中は高さを保って待ちを示し、応答から件数・最初の兆候・影響の大きい対象を 1 行で出す（取得は増やさない）', async () => {
      setup()
      renderTimeline()
      const region = clueSummary()
      expect(region).toHaveAttribute('aria-busy', 'true')
      expect(region).toHaveTextContent('手掛かりを読み込み中…')
      expect(region).not.toHaveTextContent(/0 件|検知していません/)
      // 調査の見出しの外（固定の見出しの高さを増やさない）に置く。
      expect(investigationHeader()).not.toContainElement(region)
      await answer(0, withPatterns())
      expect(region).toHaveAttribute('aria-busy', 'false')
      const button = within(region).getByRole('button')
      expect(button).toHaveTextContent('障害パターン 2 件')
      expect(button).toHaveTextContent('ホストの切断の繰り返し・PDL')
      expect(button).toHaveTextContent(`最初の兆候 ${formatIsoInTimeZone('2026-03-22T00:10:00', 'UTC')}`)
      expect(button).toHaveTextContent('影響の大きい対象 vm-a（3 件）')
      expect(button).toHaveAccessibleName(/^手掛かりを見る: 障害パターン 2 件/)
      expect(harness.calls).toHaveLength(1)
    })

    it('押すと手掛かりの区画の「検知と変更」へ移り、段 2 にする', async () => {
      setup()
      renderTimeline()
      await answer(0, withPatterns())
      fireEvent.click(screen.getByRole('tab', { name: /^初出と平常比較/ }))
      fireEvent.click(within(clueSummary()).getByRole('button'))
      expect(screen.getByRole('heading', { name: '自動で見つけた手掛かり', exact: true })).toHaveFocus()
      expect(screen.getByRole('tab', { name: /^検知と変更/ })).toHaveAttribute('aria-selected', 'true')
      // 「手掛かりを見る」と同じく、手掛かりの段を済みにする。
      expect(investigationSteps().querySelector('button[aria-current="step"]')).toHaveTextContent('2 手掛かりを見つける（済み）')
    })

    it('0 件なら検知していないことを、イベントを取得していなければ未取得を書く', async () => {
      setup()
      renderTimeline()
      await answer(0)
      expect(clueSummary()).toHaveTextContent('障害パターンは検知していません')
    })

    it('読み込みに失敗したときは alert を重ねずに文で示す', async () => {
      setup()
      renderTimeline()
      await act(async () => harness.calls[0].resolve(jsonResponse({ detail: 'failed' }, 500)))
      const region = clueSummary()
      await waitFor(() => expect(region).toHaveTextContent('読み込みに失敗したため、手掛かりはまだありません。'))
      expect(within(region).queryByRole('alert')).not.toBeInTheDocument()
      expect(within(region).queryByRole('button')).not.toBeInTheDocument()
    })

    it('条件を変えて読み直す間は前の結果の要約を残し、読み込み中と示す', async () => {
      setup()
      renderTimeline()
      await answer(0, withPatterns())
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      const region = clueSummary()
      await waitFor(() => expect(region).toHaveAttribute('aria-busy', 'true'))
      expect(region).toHaveTextContent('障害パターン 2 件')
      expect(region).toHaveTextContent('前の結果')
      await answer(1)
      expect(region).toHaveAttribute('aria-busy', 'false')
      expect(region).toHaveTextContent('障害パターンは検知していません')
    })

    it('アラームを選んでいる間は期間全体の要約と分かるように添え、押すと期間全体の手掛かりに戻してから移る', async () => {
      setupAlarmClues()
      renderTimeline()
      await answer(0)
      const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
      expect(clueSummary()).not.toHaveTextContent('期間全体')
      fireEvent.change(picker, { target: { value: ALARM_ID } })
      await screen.findByRole('region', { name: 'アラームの手掛かり' })
      const button = within(clueSummary()).getByRole('button')
      expect(button).toHaveTextContent('手掛かり（期間全体）')
      expect(button).toHaveAccessibleName(/^手掛かりを見る（期間全体）: /)
      fireEvent.click(button)
      expect(picker).toHaveValue('')
      expect(screen.getByRole('region', { name: '期間全体の手掛かり' })).toBeInTheDocument()
      expect(screen.queryByRole('region', { name: 'アラームの手掛かり' })).toBeNull()
      expect(screen.getByRole('heading', { name: '自動で見つけた手掛かり', exact: true })).toHaveFocus()
      expect(within(clueSummary()).getByRole('button')).not.toHaveTextContent('期間全体')
    })
  })

  describe('読み込みが済んだら調査条件の欄を畳む（Issue #544）', () => {
    const toggle = () => within(screen.getByRole('region', { name: 'タイムラインの条件' })).getByRole('button', { name: /^条件を(表示|閉じる)$/ })
    const controls = () => document.getElementById(toggle().getAttribute('aria-controls')!)!
    const expectOpen = (open: boolean) => {
      expect(toggle()).toHaveAttribute('aria-expanded', String(open))
      expect(toggle()).toHaveTextContent(open ? '条件を閉じる' : '条件を表示')
      expect(controls()).toHaveAttribute('data-expanded', String(open))
    }

    it('769px 以上では、最初の結果が出るまで開き、読み込みが済んだら畳む。見出しの「調査条件を変える」で開く', async () => {
      setup()
      renderTimeline()
      expectOpen(true)
      await answer(0)
      expectOpen(false)
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '調査条件を変える' }))
      expectOpen(true)
      expect(screen.getByRole('heading', { name: '調査条件' })).toHaveFocus()
    })

    it('入力に焦点があるとき・下書きがあるときは、読み込みが済んでも畳まない', async () => {
      setup()
      renderTimeline()
      const input = screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })
      act(() => input.focus())
      await answer(0)
      expectOpen(true)
      expect(input).toHaveFocus()
      // 焦点が外れても、勝手には畳まない（次に読み込みが済むまで開いたまま）。
      act(() => input.blur())
      expectOpen(true)
    })

    it('欄の中のボタンに焦点があるまま読み込みが済んだら畳み、焦点を「条件を表示」へ移す', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(toggle())
      const preset = screen.getByRole('button', { name: '直近 6 時間' })
      act(() => preset.focus())
      fireEvent.click(preset)
      loadDraft()
      // キーボードで確定した場合のように、焦点はプリセットのボタンに残っている。
      expect(preset).toHaveFocus()
      await answer(1)
      expectOpen(false)
      expect(toggle()).toHaveFocus()
    })

    it('値を入れる部品に焦点があるまま確定の読み込みが済んだときは畳まない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(toggle())
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      const vcenter = screen.getByRole('combobox', { name: 'vCenter' })
      act(() => vcenter.focus())
      loadDraft()
      await answer(1)
      expectOpen(true)
      expect(vcenter).toHaveFocus()
    })

    it('最初の読み込みの間に条件を変えた（下書きがある）ときは、読み込みが済んでも畳まない', async () => {
      setup()
      renderTimeline()
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      await answer(0)
      expectOpen(true)
      expect(screen.getByRole('button', { name: 'この条件で読み込む' })).toBeInTheDocument()
    })

    it('条件を読み込んで済んだら畳み、同じ条件の「更新」では開いた欄を閉じない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(toggle())
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
      await answer(1)
      expectOpen(true)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await answer(2)
      expectOpen(false)
      expect(window.location.hash).toContain('range=6h')
    })

    it('読み込みに失敗したら開いたままにし、利用者が閉じたらそれに従う', async () => {
      setup()
      renderTimeline()
      await act(async () => harness.calls[0].resolve(jsonResponse({ detail: 'failed' }, 500)))
      await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
      expectOpen(true)
      fireEvent.click(toggle())
      expectOpen(false)
    })

    it('対象の候補を出しているときは畳まない', async () => {
      window.history.replaceState(null, '', '/#/timeline?entity=vm')
      setup()
      renderTimeline()
      await answer(0)
      expect(screen.getByRole('group', { name: '対象の候補' })).toBeInTheDocument()
      expectOpen(true)
    })
  })

  describe('インシデントへの紐付け', () => {
    const time = '2026-03-22T00:10:00.123456Z'
    const config = { ...CONFIG_CHANGE, event_count: 22, event_ids: Array.from({ length: 20 }, (_, i) => i + 1) }
    const result = () => {
      const data = populated({}, { timestamp_utc: time })
      return {
        ...data,
        highlights: {
          ...data.highlights,
          config_changes: [config],
          config_changes_total: 1,
          detected_patterns: [DETECTED_PATTERN],
          detected_patterns_total: 1,
        },
      }
    }

    const expectLinkRequest = async (
      region: HTMLElement, items: unknown[], notice?: string,
      selection?: { buttonDescription: string; dialogDescription: string },
    ) => {
      const sent = vi.fn()
      harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, (_url, init) => {
        sent(JSON.parse(String(init?.body)))
        return jsonResponse({
          added: 2,
          results: [{ id: 1, result: 'added', link_id: 1 }, { id: 2, result: 'added', link_id: 2 }, { id: 3, result: 'not_found' }],
        })
      })
      harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
      fireEvent.click(within(region).getByRole('button', { name: 'インシデントに追加', description: selection?.buttonDescription }))
      const dialog = screen.getByRole('dialog', { name: 'インシデントに追加', description: selection?.dialogDescription })
      const picker = within(dialog)
      if (selection) expect(picker.getByText(selection.dialogDescription)).toBeVisible()
      if (notice) expect(picker.getByText(notice)).toBeVisible()
      await picker.findByRole('option', { name: INCIDENT_TITLE })
      fireEvent.change(picker.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
      fireEvent.click(picker.getByRole('button', { name: '追加' }))
      expect(await picker.findByText('2 件を追加しました。1 件は見つかりませんでした')).toBeVisible()
      expect(sent).toHaveBeenCalledWith({ items })
    }

    /** 裏付けの候補を 1 件選び、「選んだ 1 件をインシデントに追加」で送る（Issue #544）。 */
    const expectCandidateLinkRequest = async (summary: string, items: unknown[]) => {
      const sent = vi.fn()
      harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, (_url, init) => {
        sent(JSON.parse(String(init?.body)))
        return jsonResponse({ added: 1, results: [{ id: 12, result: 'added', link_id: 1 }] })
      })
      harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
      const list = within(screen.getByRole('list', { name: '裏付けとして追加する候補' }))
      fireEvent.click(list.getByRole('checkbox', { name: summary }))
      fireEvent.click(screen.getByRole('button', { name: '選んだ 1 件をインシデントに追加' }))
      const dialog = screen.getByRole('dialog', { name: 'インシデントに追加', description: summary })
      const picker = within(dialog)
      expect(picker.getByText(summary)).toBeVisible()
      await picker.findByRole('option', { name: INCIDENT_TITLE })
      fireEvent.change(picker.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
      fireEvent.click(picker.getByRole('button', { name: '追加' }))
      expect(await picker.findByText('選んだ 1 件の候補は、すべてインシデントに紐付いています。')).toBeVisible()
      expect(sent).toHaveBeenCalledWith({ items })
    }

    describe('裏付けの候補を選んでまとめて追加する（Issue #544）', () => {
      const candidateList = () => within(screen.getByRole('list', { name: '裏付けとして追加する候補' }))
      const addSelected = (count: number) => screen.getByRole('button', { name: `選んだ ${count} 件をインシデントに追加` })
      const openAndPick = async () => {
        const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
        await dialog.findByRole('option', { name: INCIDENT_TITLE })
        fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
        fireEvent.click(dialog.getByRole('button', { name: '追加' }))
        return dialog
      }

      it('候補を 1 行ずつのチェックボックスにし、選んだ件数をボタンと状態の文で示す。0 件では押せない', async () => {
        setup()
        renderTimeline()
        await answer(0, result())
        const list = candidateList()
        expect(list.getAllByRole('listitem')).toHaveLength(3)
        expect(list.queryByRole('button')).not.toBeInTheDocument()
        const empty = addSelected(0)
        expect(empty).toBeDisabled()
        expect(empty).toHaveAccessibleDescription('追加する候補を選んでください')
        const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
        // 0 件の理由はボタンの説明に出すので、状態の文は空にして重ねない。
        expect(evidence.getByRole('status')).toBeEmptyDOMElement()
        // 名前（読み上げ）は区別に要る全文を持つ。
        fireEvent.click(list.getByRole('checkbox', { name: /^障害パターン「ホストの切断の繰り返し」・esx-pattern・vc-pattern・.*先頭イベント ID 11$/ }))
        fireEvent.click(list.getByRole('checkbox', { name: /^最初の兆候/ }))
        expect(addSelected(2)).toBeEnabled()
        expect(evidence.getByRole('status')).toHaveTextContent('2 件を選んでいます')
      })

      it('選んだ候補を 1 回の操作で順に送り、それぞれの結果と証跡を残す（イベントとアラートの API は今のまま）', async () => {
        setup()
        renderTimeline()
        const data = result()
        const alertFirst = data.items[1]
        await answer(0, { ...data, highlights: { ...data.highlights, first_signal: alertFirst } })
        const events = vi.fn()
        const alerts = vi.fn()
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, (_url, init) => {
          const body = JSON.parse(String(init?.body)) as { items: { id: number }[] }
          events(body)
          return jsonResponse({ added: body.items.length, results: body.items.map(({ id }) => ({ id, result: 'added', link_id: id })) })
        })
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/alerts`, (_url, init) => {
          alerts(JSON.parse(String(init?.body)))
          return jsonResponse({ added: 0, results: [{ id: 2, result: 'already_linked' }] })
        })
        harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
        for (const checkbox of candidateList().getAllByRole('checkbox')) fireEvent.click(checkbox)
        fireEvent.click(addSelected(3))
        const dialog = await openAndPick()
        expect(await dialog.findByText('選んだ 3 件の候補は、すべてインシデントに紐付いています。')).toBeVisible()
        expect(dialog.getByText(`1. 「${DETECTED_PATTERN.title}」: 3 件を追加しました`)).toBeVisible()
        expect(dialog.getByText('3. 「CPU 高負荷: 発火」: 1 件はすでに紐付いています')).toBeVisible()
        expect(events).toHaveBeenCalledTimes(2)
        expect(alerts).toHaveBeenCalledWith({ items: [{ id: 2, occurred_at: alertFirst.timestamp_utc }] })
        fireEvent.click(dialog.getByRole('button', { name: '閉じる' }))
        const linked = within(await screen.findByRole('list', { name: 'この画面から追加した証跡' }))
        expect(linked.getAllByRole('listitem')).toHaveLength(3)
        // 送ったら選択を空にし、同じ候補をそのまま送り直させない。
        for (const checkbox of candidateList().getAllByRole('checkbox')) expect(checkbox).not.toBeChecked()
        expect(addSelected(0)).toBeDisabled()
      })

      it('途中で通信が切れたら止め、追加できた候補・反映が分からない候補・送らなかった候補を分けて知らせ、再送させない', async () => {
        setup()
        renderTimeline()
        await answer(0, result())
        let call = 0
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, () => {
          call += 1
          if (call === 2) throw new TypeError('Failed to fetch')
          return jsonResponse({ added: 1, results: [{ id: 11, result: 'added', link_id: 1 }] })
        })
        harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
        for (const checkbox of candidateList().getAllByRole('checkbox')) fireEvent.click(checkbox)
        fireEvent.click(addSelected(3))
        const dialog = await openAndPick()
        const message = '選んだ 3 件のうち 1 件の候補がインシデントに紐付いています。途中で失敗したため、残りの候補は送っていません。'
        expect(await dialog.findByText(message)).toBeVisible()
        expect(dialog.getByText(`1. 「${DETECTED_PATTERN.title}」: 1 件を追加しました`)).toBeVisible()
        expect(dialog.getByText(/^2\. 「VM の構成変更」: 送信に失敗しました。/)).toBeVisible()
        expect(dialog.getByText('3. 「VmPoweredOffEvent」: 送っていません')).toBeVisible()
        expect(call).toBe(2)
        expect(dialog.queryByRole('button', { name: '追加' })).not.toBeInTheDocument()
        expect(dialog.getByRole('status')).toHaveTextContent(message)
        fireEvent.click(dialog.getByRole('button', { name: '閉じる' }))
        expect(within(await screen.findByRole('list', { name: 'この画面から追加した証跡' })).getAllByRole('listitem')).toHaveLength(1)
        // 反映が分からない候補を含むので、選択を空にして同じ画面から送り直させない。
        for (const checkbox of candidateList().getAllByRole('checkbox')) expect(checkbox).not.toBeChecked()
        expect(addSelected(0)).toBeDisabled()
      })

      it('選んだ候補が新しい結果に無くなったら、選んだ数から外す', async () => {
        setup()
        renderTimeline()
        await answer(0, result())
        fireEvent.click(candidateList().getByRole('checkbox', { name: /^障害パターン/ }))
        fireEvent.click(candidateList().getByRole('checkbox', { name: /^最初の兆候/ }))
        fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
        // 読み込み中は前の結果の候補と選択を残す。
        expect(addSelected(2)).toBeEnabled()
        const data = result()
        await answer(1, { ...data, highlights: { ...data.highlights, detected_patterns: [], detected_patterns_total: 0 } })
        expect(addSelected(1)).toBeEnabled()
        expect(candidateList().getByRole('checkbox', { name: /^最初の兆候/ })).toBeChecked()
        // 候補が戻っても、前のチェックを黙って復活させない。
        fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
        await answer(2, result())
        expect(candidateList().getByRole('checkbox', { name: /^障害パターン/ })).not.toBeChecked()
        expect(addSelected(1)).toBeEnabled()
      })
    })

    it.each([
      ['構成変更', config, '22 件のうち、先頭の 20 件を追加します'],
      ['検知した障害パターン', DETECTED_PATTERN, undefined],
    ] as const)('%s はイベント ID と期間を送る', async (name, card, notice) => {
      setup()
      renderTimeline()
      await answer(0, result())
      const region = await screen.findByRole('region', { name })
      await expectLinkRequest(region, card.event_ids.map((id) => ({
        id, occurred_from: card.first_utc, occurred_to: card.last_utc,
      })), notice)
    })

    it('同時刻のデバイス不明の PDL から選んだイベントだけを送る', async () => {
      setup()
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      renderTimeline()
      const data = result()
      const pdl = {
        ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL',
        subject: 'device' as const, device_id: null, event_count: 1,
        last_utc: DETECTED_PATTERN.first_utc,
      }
      await answer(0, { ...data, highlights: {
        ...data.highlights,
        detected_patterns: [{ ...pdl, event_ids: [22] }, { ...pdl, event_ids: [23] }],
        detected_patterns_total: 2,
      } })
      const region = await screen.findByRole('region', { name: '検知した障害パターン' })
      const at = formatIsoInTimeZone(pdl.first_utc, 'UTC')
      await expectLinkRequest(region, [{ id: 23, occurred_from: pdl.first_utc, occurred_to: pdl.last_utc }], undefined, {
        buttonDescription: `PDL esx-pattern デバイスを特定できません（イベント ID 23） ${at}`,
        dialogDescription: `esx-pattern・vc-pattern・デバイスを特定できません（イベント ID 23）・${at}・1 件`,
      })
    })

    it.each([0, 1])('同じデバイスの別時刻の PDL では選んだカードの先頭 20 件までを送る（%i）', async (index) => {
      setup()
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      renderTimeline()
      const data = result()
      const pdl = {
        ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL', subject: 'device' as const, device_id: 'naa.a01',
      }
      const cards = [
        { ...pdl, first_utc: '2026-03-22T00:00:00Z', last_utc: '2026-03-22T00:04:00Z',
          event_count: 2, event_ids: [20, 21] },
        { ...pdl, first_utc: '2026-03-22T00:15:00Z', last_utc: '2026-03-22T00:20:00Z',
          event_count: 22, event_ids: Array.from({ length: 20 }, (_, i) => i + 30) },
      ]
      await answer(0, { ...data, highlights: {
        ...data.highlights, detected_patterns: cards, detected_patterns_total: cards.length,
      } })
      const region = await screen.findByRole('region', { name: '検知した障害パターン' })
      const card = cards[index]
      const at = `${formatIsoInTimeZone(card.first_utc, 'UTC')} ～ ${formatIsoInTimeZone(card.last_utc, 'UTC')}`
      const notice = index === 1 ? '22 件のうち、先頭の 20 件を追加します' : undefined
      await expectLinkRequest(region, card.event_ids.map((id) => ({
        id, occurred_from: card.first_utc, occurred_to: card.last_utc,
      })), notice, {
        buttonDescription: `PDL esx-pattern デバイス naa.a01 ${at}`,
        dialogDescription: `esx-pattern・vc-pattern・デバイス naa.a01・${at}・${card.event_count} 件・先頭イベント ID ${card.event_ids[0]}`,
      })
    })

    describe('まとまりのカードと候補（Issue #573 の PR D）', () => {
      const member = (n: number, moid: string, ids: number[]) => ({
        ...DETECTED_PATTERN, pattern_id: 'pdl', title: 'PDL', level: 'critical' as const, subject: 'device' as const,
        device_id: 'naa.600a', entity_moid: moid, entity_name: `esx-${n}`, entity_type: 'HostSystem',
        first_utc: `2026-03-22T00:0${n}:00Z`, last_utc: `2026-03-22T00:0${n}:00Z`, event_count: ids.length, event_ids: ids,
      })
      const groupResult = (members: ReturnType<typeof member>[], hostCount: number) => {
        const data = result()
        return { ...data, highlights: {
          ...data.highlights,
          detected_patterns: members, detected_patterns_total: members.length,
          detected_pattern_rows: [{ kind: 'group', group: {
            group_id: '0123456789abcdef', pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: VC,
            vcenter_name: 'vc-pattern', scope: { kind: 'device', moid: null, name: null, device_id: 'naa.600a' }, host_count: hostCount,
            first_utc: members[0].first_utc, last_utc: members[members.length - 1].last_utc,
            event_count: members.reduce((sum, m) => sum + m.event_count, 0), members, members_total: members.length,
          } }],
          detected_pattern_rows_total: 1,
        } }
      }
      const members = [member(1, 'host-1', [31, 35]), member(2, 'host-2', [32]), member(3, 'host-1', [33])]

      it('ホストごとの検知のカードで、検知の最初の時刻・ホスト・vCenter で照会し、見出しには照会を出さない（Issue #562 の PR F1b）', async () => {
        setup()
        const lookup = vi.fn((url: string) => jsonResponse({
          vcenter_id: VC, device_id: 'naa.600a', host_moid: null, at: new URL(url, 'http://localhost').searchParams.get('at'),
          datastore_status: 'unknown_device', datastores_recorded_since: null, datastores_last_success_at: null,
          datastores: [], vm_status: 'ok', vms_recorded_since: null, vms: { items: [], total: 0 },
        }))
        harness.extra.set('/api/inventory/storage/device-lookup?', lookup)
        renderTimeline()
        // 1 件目は最初と最後の時刻が違う。2 件目は対象がホストでない検知（ホストを渡さない）。
        const spread = [
          { ...member(1, 'host-1', [31]), last_utc: '2026-03-22T00:04:00Z' },
          { ...member(2, 'ds-9', [32]), entity_type: 'Datastore', entity_name: 'ds-x' },
        ]
        await answer(0, groupResult(spread, 1))
        const region = await screen.findByRole('region', { name: '検知した障害パターン' })
        const group = region.querySelector('li.timeline-highlights__pattern-group')!
        // まとまりの見出し（ホストごとの検知の折りたたみの外）には照会を出さない。
        expect(group.querySelectorAll(':scope > div > details.timeline-device-lookup')).toHaveLength(0)
        const lookups = within(region).getAllByText('このデバイスのデータストアと VM', { selector: 'summary' })
        expect(lookups).toHaveLength(2)
        for (const summary of lookups) expect(summary.closest('.timeline-highlights__pattern-members')).not.toBeNull()
        for (const summary of lookups) fireEvent.click(summary)
        await waitFor(() => expect(lookup).toHaveBeenCalledTimes(2))
        const params = lookup.mock.calls.map(([url]) => Object.fromEntries(new URL(url, 'http://localhost').searchParams))
        expect(params).toEqual([
          { vcenter_id: VC, device_id: 'naa.600a', at: spread[0].first_utc, host_moid: 'host-1' },
          { vcenter_id: VC, device_id: 'naa.600a', at: spread[1].first_utc },
        ])
      })

      it('見出しの追加は、ホストごとに最初の検知の先頭のイベントを 1 件ずつ送る', async () => {
        setup()
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
        renderTimeline()
        await answer(0, groupResult(members, 2))
        const region = await screen.findByRole('region', { name: '検知した障害パターン' })
        const at = `${formatIsoInTimeZone(members[0].first_utc, 'UTC')} ～ ${formatIsoInTimeZone(members[2].last_utc, 'UTC')}`
        await expectLinkRequest(region, [
          { id: 31, occurred_from: members[0].first_utc, occurred_to: members[0].last_utc },
          { id: 32, occurred_from: members[1].first_utc, occurred_to: members[1].last_utc },
        ], 'ホスト 2 台の、それぞれ最初のイベントを 1 件ずつ追加します', {
          buttonDescription: `PDL デバイス naa.600a のホスト 2 台 ${at}`,
          dialogDescription: `デバイス naa.600a のホスト 2 台・vc-pattern・${at}・4 件`,
        })
      })

      it('ホストが 20 台を超えると、先頭の 20 台分を追加すると添える', async () => {
        setup()
        renderTimeline()
        const many = Array.from({ length: 25 }, (_, i) => ({ ...member(1, `host-${i}`, [100 + i]), entity_name: `esx-${i}` }))
        await answer(0, groupResult(many, 25))
        const region = await screen.findByRole('region', { name: '検知した障害パターン' })
        await expectLinkRequest(region, many.slice(0, 20).map((m) => ({
          id: m.event_ids[0], occurred_from: m.first_utc, occurred_to: m.last_utc,
        })), 'ホスト 25 台のうち、先頭の 20 台分（それぞれ最初のイベント）を追加します', {
          buttonDescription: `PDL デバイス naa.600a のホスト 25 台 ${formatIsoInTimeZone(many[0].first_utc, 'UTC')}`,
          dialogDescription: `デバイス naa.600a のホスト 25 台・vc-pattern・${formatIsoInTimeZone(many[0].first_utc, 'UTC')}・25 件`,
        })
      })

      it('裏付けの候補は、まとまりを 1 件にし、メンバーを別の候補にしない', async () => {
        setup()
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
        renderTimeline()
        await answer(0, groupResult(members, 2))
        const list = within(screen.getByRole('list', { name: '裏付けとして追加する候補' }))
        const patternCandidates = list.getAllByRole('checkbox', { name: /^障害パターン/ })
        expect(patternCandidates).toHaveLength(1)
        const at = `${formatIsoInTimeZone(members[0].first_utc, 'UTC')} ～ ${formatIsoInTimeZone(members[2].last_utc, 'UTC')}`
        expect(patternCandidates[0]).toHaveAccessibleName(
          `障害パターン「PDL」・デバイス naa.600a のホスト 2 台・vc-pattern・${at}・4 件・先頭イベント ID 31、32`,
        )
      })

      it('裏付けの候補は、カードと同じ行の順に並べる（まとまりを先にしない）', async () => {
        setup()
        renderTimeline()
        const data = groupResult(members, 2)
        const single = { ...DETECTED_PATTERN, event_ids: [41], event_count: 1 }
        const rows = data.highlights.detected_pattern_rows
        await answer(0, { ...data, highlights: {
          ...data.highlights,
          detected_patterns: [single, ...members], detected_patterns_total: 4,
          detected_pattern_rows: [{ kind: 'detection', detection: single }, ...rows], detected_pattern_rows_total: 2,
        } })
        const list = within(screen.getByRole('list', { name: '裏付けとして追加する候補' }))
        expect(list.getAllByRole('checkbox').map((box) => box.getAttribute('aria-label') ?? box.closest('label')?.textContent ?? ''))
          .toEqual([
            expect.stringMatching(new RegExp(`^障害パターン「${DETECTED_PATTERN.title}」・esx-pattern`)),
            expect.stringMatching(/^障害パターン「PDL」・デバイス naa\.600a/),
            expect.stringMatching(/^構成変更/),
            expect.stringMatching(/^最初の兆候/),
          ])
      })
    })

    it('まとめた行は先頭の 1 件とその発生時刻を送る', async () => {
      setup()
      renderTimeline()
      await answer(0, result())
      await openFirstRow()
      const region = screen.getByRole('region', { name: /VmPoweredOffEvent の詳細/ })
      await expectLinkRequest(region, [{ id: 1, occurred_at: time }], 'まとめた 3 件のうち、先頭の 1 件を追加します')
    })

    it('同じ名前・時刻の裏付け候補を区別して送信し、証跡の名前とリンクを画面を開いている間だけ残す', async () => {
      setup()
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      const view = renderTimeline()
      const data = result()
      const patterns = [11, 12].map((id) => ({
        ...DETECTED_PATTERN, event_ids: [id], event_count: 1, subject: 'device', device_id: null,
      }))
      await answer(0, { ...data, highlights: { ...data.highlights, detected_patterns: patterns, detected_patterns_total: 2 } })
      const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
      const list = evidence.getByRole('list', { name: '裏付けとして追加する候補' })
      expect(within(list).getAllByRole('listitem')).toHaveLength(4)
      expect(within(list).getByText(/^構成変更「VM の構成変更」/)).toBeVisible()
      expect(within(list).getByText(/^最初の兆候「VmPoweredOffEvent」/)).toBeVisible()
      expect(evidence.getByText('この一覧は画面を再読み込みすると消えます。')).toBeVisible()
      expect(evidence.queryByRole('link')).not.toBeInTheDocument()
      const at = `${formatIsoInTimeZone(DETECTED_PATTERN.first_utc, 'UTC')} ～ ${formatIsoInTimeZone(DETECTED_PATTERN.last_utc, 'UTC')}`
      const summary = `障害パターン「${DETECTED_PATTERN.title}」・esx-pattern・vc-pattern・デバイスを特定できません・${at}・1 件・先頭イベント ID 12`
      await expectCandidateLinkRequest(summary, [{ id: 12, occurred_from: DETECTED_PATTERN.first_utc, occurred_to: DETECTED_PATTERN.last_utc }])
      const linked = await evidence.findByRole('list', { name: 'この画面から追加した証跡' })
      expect(linked).toHaveTextContent(DETECTED_PATTERN.title)
      expect(within(linked).getByRole('link', { name: `インシデントを開く（ID ${INCIDENT_ID}）` })).toHaveAttribute('href', incidentHash(INCIDENT_ID))
      const clear = screen.getByRole('dialog', { name: 'インシデントに追加' })
      fireEvent.click(within(clear).getByRole('button', { name: '閉じる' }))

      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      expect(evidence.getByText('表示中の前の結果から作った候補です。')).toBeVisible()
      await answer(1, emptyViewResponse())
      expect(evidence.queryByRole('list', { name: '裏付けとして追加する候補' })).not.toBeInTheDocument()
      expect(linked).toBeVisible()
      view.unmount()
      setup()
      renderTimeline()
      await answer(0)
      expect(screen.queryByRole('list', { name: 'この画面から追加した証跡' })).not.toBeInTheDocument()
    })

    it('同じ証跡を二つのインシデントに追加したときは行とリンクを相手の ID で見分けられる', async () => {
      setup()
      const [incident] = INCIDENT_LIST.items
      const second = { ...incident, id: '22222222-2222-4222-8222-222222222222', title: 'もう一つの調査' }
      harness.extra.set('/api/incidents?', () => jsonResponse({ items: [incident, second], total: 2 }))
      renderTimeline()
      await answer(0, result())
      const candidates = within(screen.getByRole('list', { name: '裏付けとして追加する候補' }))
      for (const { id, title } of [incident, second]) {
        harness.extra.set(`/api/incidents/${id}/events`, () => jsonResponse({
          added: 1, results: [{ id: 1, result: 'added', link_id: 1 }],
        }))
        // 送ると選択が空になるので、毎回選び直す。
        fireEvent.click(candidates.getByRole('checkbox', { name: /^最初の兆候/ }))
        fireEvent.click(screen.getByRole('button', { name: '選んだ 1 件をインシデントに追加' }))
        const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
        await dialog.findByRole('option', { name: title })
        fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: id } })
        fireEvent.click(dialog.getByRole('button', { name: '追加' }))
        fireEvent.click(await dialog.findByRole('button', { name: '閉じる' }))
      }
      const evidence = within(screen.getByRole('list', { name: 'この画面から追加した証跡' }))
      expect(evidence.getAllByRole('listitem')).toHaveLength(2)
      for (const { id } of [incident, second]) {
        const link = evidence.getByRole('link', { name: `インシデントを開く（ID ${id}）` })
        expect(link).toHaveAttribute('href', incidentHash(id))
        expect(link.closest('li')).toHaveTextContent(`VmPoweredOffEvent インシデントを開く（ID ${id}）`)
      }
    })

    it('viewer には一覧の行、各手掛かりのカード、裏付けの候補とチャットの操作を理由付きで出し、押せない', async () => {
      setup()
      const onOpenInChat = vi.fn()
      renderTimeline({ viewer: true, onOpenInChat })
      await answer(0, result())
      await openFirstRow()
      const action = { name: 'インシデントに追加' }
      for (const name of [/VmPoweredOffEvent の詳細/, '検知した障害パターン', '構成変更']) {
        expectViewerButton(within(screen.getByRole('region', { name })).getByRole('button', action))
      }
      const evidence = within(screen.getByRole('region', { name: 'インシデントに記録' }))
      const list = evidence.getByRole('list', { name: '裏付けとして追加する候補' })
      const reasons = evidence.getAllByText(VIEWER_REASON, { exact: true })
      expect(reasons).toHaveLength(1)
      const [reason] = reasons
      expect(reason).toBeVisible()
      expect(reason.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(list).not.toHaveTextContent(VIEWER_REASON)
      const checkboxes = within(list).getAllByRole('checkbox')
      expect(checkboxes).toHaveLength(3)
      checkboxes.forEach((checkbox) => {
        expect(checkbox).toBeDisabled()
        expect(checkbox.getAttribute('aria-describedby')?.split(/\s+/)).toContain(reason.id)
      })
      expect(within(list).queryByRole('button')).not.toBeInTheDocument()
      expectViewerButton(evidence.getByRole('button', { name: '選んだ 0 件をインシデントに追加' }), reason)
      expectViewerButton(screen.getByRole('button', { name: 'この範囲をチャットで分析' }))
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(onOpenInChat).not.toHaveBeenCalled()
    })
  })

  describe('段の状態と次にすること', () => {
    const ANCHOR = '2026-03-22T00:30:00Z'
    const stepButton = (step: number) =>
      within(investigationSteps()).getByRole('button', { name: new RegExp(`^${step} `) })
    const currentStepNumber = () =>
      Number(investigationSteps().querySelector('button[aria-current="step"]')?.textContent?.match(/\d/)?.[0])
    const nextGroup = () => within(investigationHeader()).getByRole('group', { name: '次にすること' })
    const nextText = () => nextGroup().querySelector('.timeline-investigation-header__next-text')
    const nextLive = () => nextGroup().querySelector('[aria-live]')
    const isDone = (step: number) => /（済み）$/.test(stepButton(step).textContent ?? '')
    const isStale = (step: number) => /（要確認）$/.test(stepButton(step).textContent ?? '')
    /** 要確認の説明。4 行目の表示結果の注記の組に入る（5.3）。 */
    const staleNote = () => within(investigationHeader()).queryByText(/の段の結果は前と変わっています。/)
    const destination = (name: string) => within(investigationSteps()).getByRole('button', { name })
    /** 状態の行（role="status"）。拡大・起点の知らせと要確認の短い形はここに入る（決定 B）。 */
    const loadingStatus = () => within(investigationHeader()).getByRole('status', { name: 'タイムラインの読み込み' })
    const statusLine = () => loadingStatus().parentElement!
    /** 状態の行の知らせ（読み込みの文の後ろに置く）。 */
    const lineNote = () => within(investigationHeader()).getByRole('status', { name: '条件変更の知らせ' })
    const zoomFirstBucket = async () => {
      const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
      chart.focus()
      fireEvent.keyDown(chart, { key: 'ArrowRight' })
      fireEvent.keyDown(chart, { key: 'Enter' })
    }

    it('読み込みが終わっても同じ知らせのライブ領域を更新せず、知らせの文が替わるときだけ更新する', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const loading = loadingStatus()
      const note = lineNote()
      expect(loading.nextElementSibling).toBe(note)
      // コールバックの実行時期に依存せず、知らせの DOM 更新の有無を同じ描画で確認する。
      const changed = vi.fn()
      const noteObserver = new MutationObserver(changed)
      noteObserver.observe(note, { childList: true, characterData: true, subtree: true })
      try {
        await zoomFirstBucket()
        expect(note).toHaveTextContent('拡大した期間で読み直しました。')
        expect(noteObserver.takeRecords().length + changed.mock.calls.length).toBeGreaterThan(0)
        changed.mockClear()
        await answer(1)
        expect(loading).toHaveTextContent('件の出来事を表示しています')
        expect(lineNote()).toBe(note)
        expect(note).toHaveTextContent('拡大した期間で読み直しました。')
        expect(noteObserver.takeRecords()).toHaveLength(0)
        expect(changed).not.toHaveBeenCalled()
        expect(loading).not.toHaveTextContent('拡大した期間で読み直しました。')
        const live = investigationHeader().querySelectorAll('[aria-live], [role="status"], [role="alert"]')
        expect(Array.from(live).filter((el) => el.textContent?.includes('拡大した期間で読み直しました。'))).toEqual([note])
      } finally {
        noteObserver.disconnect()
      }
    })

    it.each([
      ['直接開く', '/#/timeline', () => populated(), 2],
      ['起点付き', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`, () => populated({ anchor_utc: ANCHOR }), 3],
      ['対象を絞る', FIXED_IMPACT_HASH, () => populated(), 3],
      ['0 件', '/#/timeline', () => emptyViewResponse(), 1],
      ['起点付きの失敗', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`, null, 1],
    ] as const)('入口ごとの段から始め（%s）、入口ではフォーカスを動かさない', async (_name, hash, response, step) => {
      window.history.replaceState(null, '', hash)
      setup()
      renderTimeline()
      if (response) {
        await answer(0, response())
      } else {
        await waitFor(() => expect(harness.calls).toHaveLength(1))
        await act(async () => harness.calls[0].resolve(jsonResponse({ detail: 'boom' }, 500)))
        await screen.findByRole('alert')
      }
      expect(currentStepNumber()).toBe(step)
      expect(document.activeElement).toBe(document.body)
    })

    it('対象を絞る入口では、次にすることで「影響範囲と変更を見る」を勧める', async () => {
      window.history.replaceState(null, '', FIXED_IMPACT_HASH)
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '影響範囲と変更を見る' }))
      expect(screen.getByRole('heading', { name: '絞った対象の影響範囲と変更' })).toHaveFocus()
      expect(isDone(3)).toBe(true)
      // 対象を絞る入口の順の次は「出来事の一覧を見る」（段 3 では塗りのボタンを出さず文だけ）。
      expect(nextText()).toHaveTextContent('一覧の行を開き、内容と前後の出来事を確かめます。')
    })

    it('起点付きの入口は件数の推移のマーカーを省いて始め、「出来事のマーカー」で切り替え、入口を決め直すと入口の形に戻す', async () => {
      window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`)
      setup()
      renderTimeline()
      await answer(0, populated({ anchor_utc: ANCHOR }))
      const overview = within(screen.getByRole('region', { name: '件数の推移' }))
      const toggle = overview.getByRole('button', { name: '出来事のマーカー' })
      const markers = () => screen.queryByRole('region', { name: '重要な出来事と構成変更' })
      expect(toggle).toHaveAttribute('aria-pressed', 'false')
      expect(markers()).not.toBeInTheDocument()
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-pressed', 'true')
      expect(markers()).toBeInTheDocument()
      // 条件を変えても（入口を決め直さないので）切り替えを保つ。
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '起点を解除' }))
      await answer(1)
      expect(overview.getByRole('button', { name: '出来事のマーカー' })).toHaveAttribute('aria-pressed', 'true')
      // 直接開く URL へ移ると、マーカーを出した形に戻る。起点付きの URL へ移ると、また省く。
      act(() => {
        window.history.replaceState(null, '', '/#/timeline?range=6h')
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      await answer(2)
      fireEvent.click(overview.getByRole('button', { name: '出来事のマーカー' }))
      expect(markers()).not.toBeInTheDocument()
      act(() => {
        window.history.replaceState(null, '', '/#/timeline?range=1h')
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      await answer(3)
      expect(overview.getByRole('button', { name: '出来事のマーカー' })).toHaveAttribute('aria-pressed', 'true')
      expect(markers()).toBeInTheDocument()
      act(() => {
        window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`)
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      await answer(4, populated({ anchor_utc: ANCHOR }))
      expect(overview.getByRole('button', { name: '出来事のマーカー' })).toHaveAttribute('aria-pressed', 'false')
      expect(markers()).not.toBeInTheDocument()
    })

    it('段 1 は読み込めると「（済み）」、0 件は「（要確認）」になり、次にすることが段 1 の操作を勧める', async () => {
      setup()
      renderTimeline()
      await answer(0, emptyViewResponse())
      expect(stepButton(1)).toHaveTextContent(/（要確認）$/)
      expect(within(nextGroup()).getByRole('button', { name: '期間を広げる' })).toBeVisible()
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '期間を広げる' }))
      await answer(1)
      expect(harness.calls[1].body.from).toBe(new Date(Date.now() - 6 * 3_600_000).toISOString().slice(0, 13) + harness.calls[1].body.from.slice(13))
      expect(stepButton(1)).toHaveTextContent(/（済み）$/)
    })

    it('URL の誤りでは、再読み込みではなく調査条件を見直す操作を勧める', async () => {
      window.history.replaceState(null, '', '/#/timeline?from=nope')
      setup()
      renderTimeline()
      await screen.findByRole('alert')
      expect(stepButton(1)).toHaveTextContent(/（要確認）$/)
      expect(within(nextGroup()).queryByRole('button', { name: '再読み込み' })).not.toBeInTheDocument()
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '調査条件を見直す' }))
      expect(screen.getByRole('heading', { name: '調査条件' })).toHaveFocus()
    })

    it('対象名だけで絞ると段 1 を要確認にし、「対象を選ぶ」で先頭の候補へ移る。候補を押すと vCenter と moid で絞る', async () => {
      window.history.replaceState(null, '', '/#/timeline?entity=vm')
      setup()
      renderTimeline()
      await answer(0)
      expect(stepButton(1)).toHaveTextContent(/（要確認）$/)
      expect(nextText()).toHaveTextContent('対象「vm」は名前の部分一致で絞っていて')
      const candidates = within(screen.getByRole('group', { name: '対象の候補' }))
      // 候補は vCenter と moid を持つ行の対象だけ（VM 無しのアラートの行は入らない）。
      expect(candidates.getAllByRole('button')).toHaveLength(1)
      const candidate = candidates.getByRole('button', { name: 'vm-a（VM・vm-10 / vc-main）に決める' })
      // 決めるまでは、絞った対象の影響範囲と変更に理由と「候補から選ぶ」を出す。
      const target = within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
      expect(target.getByText(/対象「vm」は名前の部分一致で、1 つに決まっていません。/)).toBeVisible()
      expect(target.queryByRole('button', { name: /で絞る$/ })).not.toBeInTheDocument()
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '対象を選ぶ' }))
      expect(candidate).toHaveFocus()
      expect(currentStepNumber()).toBe(1)
      fireEvent.click(target.getByRole('button', { name: '候補から選ぶ' }))
      expect(candidate).toHaveFocus()
      fireEvent.click(candidate)
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ vcenter_id: VC, entity: 'vm-a', entity_moid: 'vm-10' })
      expect(screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })).toHaveFocus()
      expect(screen.queryByRole('group', { name: '対象の候補' })).not.toBeInTheDocument()
      expect(stepButton(1)).toHaveTextContent(/（済み）$/)
    })

    it('対象名に一致する候補が無いときは、名前を見直すか期間を広げることを出し、「対象を見直す」で対象の欄へ移る', async () => {
      window.history.replaceState(null, '', '/#/timeline?entity=db')
      setup()
      renderTimeline()
      await answer(0)
      const message = 'この期間の出来事に一致する対象がありません。名前を見直すか、期間を広げてください。'
      expect(within(screen.getByRole('group', { name: '対象の候補' })).getByText(message)).toBeInTheDocument()
      expect(within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' })).getByText(message)).toBeVisible()
      expect(nextText()).toHaveTextContent('対象「db」に一致する対象が、この期間の出来事にありません。')
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '対象を見直す' }))
      expect(screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })).toHaveFocus()
    })

    it('条件を変えて読み直している間は、候補の欄・影響範囲の欄・次にすることのどこでも前の結果の候補を勧めない。対象の欄の入力は下書きなので候補を保つ', async () => {
      window.history.replaceState(null, '', '/#/timeline?entity=vm')
      setup()
      renderTimeline()
      await answer(0)
      const target = () => within(screen.getByRole('region', { name: '絞った対象の影響範囲と変更' }))
      const pendingText = '読み込みが終わると、調査条件の下に対象の候補を出します。'
      const expectPending = () => {
        expect(screen.queryByRole('group', { name: '対象の候補' })).not.toBeInTheDocument()
        expect(target().queryByRole('button', { name: '候補から選ぶ' })).not.toBeInTheDocument()
        expect(target().getByText(new RegExp(pendingText))).toBeVisible()
        expect(within(nextGroup()).queryByRole('button', { name: '対象を選ぶ' })).not.toBeInTheDocument()
        expect(nextText()).toHaveTextContent(pendingText)
      }
      const expectAvailable = () => {
        expect(screen.getByRole('group', { name: '対象の候補' })).toBeInTheDocument()
        expect(target().getByRole('button', { name: '候補から選ぶ' })).toBeVisible()
        expect(within(nextGroup()).getByRole('button', { name: '対象を選ぶ' })).toBeVisible()
      }
      expectAvailable()
      fireEvent.click(screen.getByRole('checkbox', { name: 'ログ' }))
      // 下書きのあいだは読み込まないので、読み込んだ結果の候補を出したまま。
      expectAvailable()
      loadDraft()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expectPending()
      await answer(1)
      expectAvailable()
      fireEvent.change(screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' }), { target: { value: 'vm-' } })
      expectAvailable()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS)
      })
      expectAvailable()
      expect(harness.calls).toHaveLength(2)
    })

    it('先頭の候補と、候補を押したあとの対象の欄は、固定の見出しの下に見えていなければ画面に出す', async () => {
      window.history.replaceState(null, '', '/#/timeline?entity=vm')
      setup()
      renderTimeline()
      await answer(0)
      const candidate = within(screen.getByRole('group', { name: '対象の候補' })).getByRole('button', { name: /に決める$/ })
      const input = screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })
      const inView = { top: 300, bottom: 330, height: 30, left: 0, right: 100, width: 100, x: 0, y: 300 }
      // 見えているときは動かさない。
      vi.spyOn(candidate, 'getBoundingClientRect').mockReturnValue({ ...inView, toJSON: () => inView } as DOMRect)
      const scrollCandidate = vi.spyOn(candidate, 'scrollIntoView')
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '対象を選ぶ' }))
      expect(candidate).toHaveFocus()
      expect(scrollCandidate).not.toHaveBeenCalled()
      // 画面の外（大きさ 0 の測り方を含む）なら、中ほどに出す。
      vi.mocked(candidate.getBoundingClientRect).mockRestore()
      fireEvent.click(within(nextGroup()).getByRole('button', { name: '対象を選ぶ' }))
      expect(scrollCandidate).toHaveBeenCalledWith({ block: 'center' })
      const scrollInput = vi.spyOn(input, 'scrollIntoView')
      fireEvent.click(candidate)
      expect(input).toHaveFocus()
      expect(scrollInput).toHaveBeenCalledWith({ block: 'center' })
      await answer(1)
    })

    it('768px 以下で条件の欄が畳まれていても、「対象を選ぶ」で欄を開いて先頭の候補へ移る', async () => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(768)
        window.history.replaceState(null, '', '/#/timeline?entity=vm')
        setup()
        renderTimeline()
        await answer(0)
        const candidate = within(screen.getByRole('group', { name: '対象の候補' })).getByRole('button', { name: /に決める$/ })
        const controls = candidate.closest<HTMLElement>('.timeline-bar__controls')!
        expect(controls.dataset.expanded).toBe('false')
        // 畳んだ欄（display: none）にはフォーカスできないことを再現する。
        const focus = candidate.focus.bind(candidate)
        vi.spyOn(candidate, 'focus').mockImplementation((options) => {
          if (controls.dataset.expanded === 'true') focus(options)
        })
        fireEvent.click(within(nextGroup()).getByRole('button', { name: '対象を選ぶ' }))
        expect(candidate).toHaveFocus()
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    it('768px 以下で条件の欄が畳まれていても、「対象を見直す」で欄を開いて対象の欄へ移る', async () => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(768)
        window.history.replaceState(null, '', '/#/timeline?entity=db')
        setup()
        renderTimeline()
        await answer(0)
        const toggle = screen.getByRole('button', { name: '条件を表示', exact: true })
        expect(toggle).toHaveAttribute('aria-expanded', 'false')
        // 畳んだ欄（display: none）にはフォーカスできないことを再現する。
        const input = screen.getByRole('searchbox', { name: '対象（ホスト・VM 名）' })
        const controls = input.closest<HTMLElement>('.timeline-bar__controls')!
        const focus = input.focus.bind(input)
        vi.spyOn(input, 'focus').mockImplementation((options) => {
          if (controls.dataset.expanded === 'true') focus(options)
        })
        fireEvent.click(within(nextGroup()).getByRole('button', { name: '対象を見直す' }))
        expect(screen.getByRole('button', { name: '条件を閉じる', exact: true })).toHaveAttribute('aria-expanded', 'true')
        expect(input).toHaveFocus()
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    it('結果が出る前に段を移ったときは、そのあとの結果が 0 件でも段 1 へ引き戻さない', async () => {
      setup()
      renderTimeline()
      await waitFor(() => expect(harness.calls).toHaveLength(1))
      fireEvent.click(stepButton(4))
      await answer(0, emptyViewResponse())
      expect(currentStepNumber()).toBe(4)
      expect(stepButton(1)).toHaveTextContent(/（要確認）$/)
    })

    it('対象が決まっていないときの「影響範囲と変更を見る」と、「期間全体」に戻すアラームの選択では済みにしない', async () => {
      setupAlarmClues()
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
      renderTimeline()
      await answer(0)
      fireEvent.click(destination('影響範囲と変更を見る'))
      expect(isDone(3)).toBe(false)
      const picker = await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
      fireEvent.change(picker, { target: { value: '' } })
      expect(isDone(2)).toBe(false)
    })

    it('起点付きでは「起点付近へ移動」を勧め、起点を外すと勧めない', async () => {
      window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`)
      setup()
      renderTimeline()
      await answer(0, populated({ anchor_utc: ANCHOR }))
      expect(within(nextGroup()).getByRole('button', { name: '起点付近へ移動' })).toBeVisible()
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '起点を解除' }))
      await answer(1)
      expect(within(nextGroup()).queryByRole('button', { name: '起点付近へ移動' })).not.toBeInTheDocument()
      // 起点付きの段 3 にいるので、直接開くと同じ順の段 3 の残り（一覧の行を開く）を勧める。
      // 段 3 の中では「出来事の一覧を見る」を塗りのボタンで勧めない（行から一覧の見出しへフォーカスを移さない）。
      expect(nextText()).toHaveTextContent(/^一覧の行を開き、/)
      expect(within(nextGroup()).queryByRole('button', { name: '出来事の一覧を見る' })).not.toBeInTheDocument()
    })

    it('次にすることの読み上げは 1 か所だけで、ボタンを押すと移って次の操作に替わる', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const group = nextGroup()
      const live = Array.from(group.querySelectorAll('[aria-live], [role="status"], [role="alert"], [aria-describedby]'))
      expect(live).toHaveLength(1)
      expect(live[0]).toHaveAttribute('aria-live', 'polite')
      expect(live[0].querySelector('button')).toBeNull()
      expect(Array.from(investigationHeader().querySelectorAll('[aria-live]')))
        .toEqual([live[0], screen.getByRole('status', { name: 'タイムラインの読み込み' })])
      // 見える文は 1 行で省略するので、全文を title でも読めるようにする。
      expect(nextText()).toHaveTextContent(/^件数の推移で、件数が急に増えた時間帯を探します。/)
      expect(nextText()).toHaveAttribute('title', nextText()!.textContent)
      expect(nextText()).not.toHaveAttribute('aria-live')
      expect(stepButton(2)).toHaveTextContent(/（次はここ）$/)

      fireEvent.click(within(group).getByRole('button', { name: '件数の推移を見る' }))
      expect(screen.getByRole('heading', { name: '件数の推移' })).toHaveFocus()
      expect(stepButton(2)).toHaveTextContent(/（済み）$/)
      expect(nextText()).toHaveTextContent(/^「自動で見つけた手掛かり」から/)
    })

    it('次にすることは、段を移ったときと、読み込みが終わって落ち着いたあとだけ読み上げる', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const status = screen.getByRole('status', { name: 'タイムラインの読み込み' })
      expect(status).toHaveTextContent('件の出来事を表示しています')
      // 結果が届いた直後は、読み込みの状態の知らせと重ねない。
      expect(nextLive()).toBeEmptyDOMElement()
      await waitFor(() => expect(nextLive()).toHaveTextContent(/^件数の推移で、/), { timeout: NEXT_ACTION_ANNOUNCE_DELAY_MS + 1000 })

      // 同じ段の中で操作して文が替わっても、読み上げは替えない。
      fireEvent.click(destination('件数の推移を見る'))
      expect(currentStepNumber()).toBe(2)
      expect(nextText()).toHaveTextContent(/^「自動で見つけた手掛かり」から/)
      expect(nextLive()).toHaveTextContent(/^件数の推移で、/)

      // 段を移ると、移った段の次にすることを読み上げる。
      fireEvent.click(stepButton(4))
      expect(nextLive()).toHaveTextContent(nextText()!.textContent!)

      // 読み直しの間とその直後は替えず、落ち着いてから読み上げる。
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
      const before = nextLive()!.textContent
      fireEvent.click(stepButton(1))
      expect(nextLive()).toHaveTextContent(before!)
      await answer(1)
      expect(nextLive()).toHaveTextContent(before!)
      await waitFor(() => expect(nextLive()).toHaveTextContent(/^条件は読み込めています。/), { timeout: NEXT_ACTION_ANNOUNCE_DELAY_MS + 1000 })
    })

    it.each([
      ['読み込みの失敗', '/#/timeline', 'failed', /^結果を読み込めませんでした。/],
      ['0 件', '/#/timeline', 'empty', /^この期間に出来事はありません。/],
      ['URL の期間の誤り', '/#/timeline?from=nope', 'invalid', /^調査条件に誤りがあるため/],
      ['起点付きで段 3 から始まる', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`, 'anchored', /に最も近い行から/],
    ] as const)('結果に合わせて段が替わる（%s）ときも、結果の知らせと同時には読み上げず、落ち着いてから読み上げる', async (_name, hash, kind, text) => {
      window.history.replaceState(null, '', hash)
      setup()
      renderTimeline()
      if (kind === 'failed') {
        await waitFor(() => expect(harness.calls).toHaveLength(1))
        await act(async () => harness.calls[0].resolve(jsonResponse({ detail: 'boom' }, 500)))
        await screen.findByRole('alert')
      } else if (kind === 'invalid') {
        await screen.findByRole('alert')
      } else {
        await answer(0, kind === 'empty' ? emptyViewResponse() : populated({ anchor_utc: ANCHOR }))
      }
      expect(currentStepNumber()).toBe(kind === 'anchored' ? 3 : 1)
      expect(nextText()).toHaveTextContent(text)
      // 結果の知らせ（status・alert）が出た描画では、次にすることを読み上げない。
      expect(nextLive()).toBeEmptyDOMElement()
      await waitFor(() => expect(nextLive()).toHaveTextContent(text), { timeout: NEXT_ACTION_ANNOUNCE_DELAY_MS + 1000 })
    })

    it('1→3→1→4→2 と移り、先に進んだ段より前にいる間だけ「次の段へ進む」を出す', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const forward = () => within(nextGroup()).queryByRole('button', { name: /^次の段へ進む/ })
      expect(currentStepNumber()).toBe(2)
      expect(forward()).toBeNull()
      fireEvent.click(stepButton(1))
      expect(currentStepNumber()).toBe(1)
      expect(forward()).toHaveTextContent('次の段へ進む（2 手掛かりを見つける）')
      fireEvent.click(stepButton(3))
      expect(currentStepNumber()).toBe(3)
      expect(forward()).toBeNull()
      fireEvent.click(stepButton(1))
      expect(forward()).toHaveTextContent('次の段へ進む（2 手掛かりを見つける）')
      fireEvent.click(stepButton(4))
      expect(currentStepNumber()).toBe(4)
      expect(forward()).toBeNull()
      fireEvent.click(stepButton(2))
      expect(currentStepNumber()).toBe(2)
      expect(screen.getByRole('heading', { name: '件数の推移' })).toHaveFocus()
      fireEvent.click(forward()!)
      expect(currentStepNumber()).toBe(3)
      expect(screen.getByRole('heading', { name: '出来事の一覧', exact: true })).toHaveFocus()
      expect(harness.calls).toHaveLength(1)
    })

    it('段 3 では確かめていた行を一覧の中央に出してフォーカスし、行が表示中の一覧に無ければ見出しへ移る', async () => {
      const originalWidth = window.innerWidth
      try {
        setViewportWidth(800)
        setup()
        renderTimeline()
        await answer(0, markerResponse())
        // 強調中でも、確かめていた行へは中央に出す。
        fireEvent.click(overviewMarker(/^アラート 6 件/))
        // 新しい順なので、強調した 3 行のうち先頭は「再発」。
        const row = await rowButton(/CPU 高負荷: 再発/)
        expect(row).toHaveFocus()
        const { scrollPage } = placeRow(row, true)
        const back = () => within(nextGroup()).queryByRole('button', { name: /^確かめていた行に戻る/ })
        // 強調で移った直後は行が見えているので、「確かめていた行に戻る」は出さない。
        expect(back()).toBeNull()
        fireEvent.click(stepButton(2))
        expect(back()).toBeNull()
        // 段 2 へ移って行が画面から外れると出す。
        scrollPage(false)
        expect(back()).toHaveTextContent(`確かめていた行に戻る（${formatTimeOnly('2026-03-22T00:34:00Z')}）`)
        const scroll = vi.spyOn(row, 'scrollIntoView').mockImplementation(() => {})
        fireEvent.click(stepButton(3))
        expect(row).toHaveFocus()
        expect(scroll).toHaveBeenLastCalledWith({ block: 'center' })
        scrollPage(true)
        expect(back()).toBeNull()
        // 段 3 にいても、行が画面から外れたら出す（今いる段は押したボタンで決めたまま）。
        scrollPage(false)
        expect(back()).toBeVisible()
        expect(currentStepNumber()).toBe(3)

        fireEvent.click(stepButton(1))
        fireEvent.click(back()!)
        expect(row).toHaveFocus()
        expect(currentStepNumber()).toBe(3)

        // 絞り込みで行が隠れたら、一覧の見出しへ移る（絞り込みは戻さない）。
        fireEvent.click(stepButton(2))
        const filter = itemFilterButton('構成変更（0）')
        fireEvent.click(filter)
        expect(back()).toBeNull()
        fireEvent.click(stepButton(3))
        expect(screen.getByRole('heading', { name: '出来事の一覧', exact: true })).toHaveFocus()
        expect(filter).toHaveAttribute('aria-pressed', 'true')
      } finally {
        setViewportWidth(originalWidth)
      }
    })

    it('一度確かめていた行に戻ったあと、見出しの高さが変わっても列をその行へ巻き戻さない', async () => {
      const observers = new Map<Element, () => void>()
      vi.stubGlobal('ResizeObserver', class {
        constructor(private readonly resize: () => void) {}
        observe(element: Element) { observers.set(element, this.resize) }
        disconnect() {}
      })
      setup()
      renderTimeline()
      await answer(0, markerResponse())
      fireEvent.click(overviewMarker(/^アラート 6 件/))
      const row = await rowButton(/CPU 高負荷: 再発/)
      const { scrollPage } = placeRow(row, true)
      fireEvent.click(stepButton(2))
      scrollPage(false)
      fireEvent.click(within(nextGroup()).getByRole('button', { name: /^確かめていた行に戻る/ }))
      expect(row).toHaveFocus()
      const header = investigationHeader()
      const column = row.closest<HTMLElement>('.timeline-workbench__column')!
      expect(column).not.toBeNull()
      // 列は見出しの下に見えている。利用者が列の中を送り、行は列の見える範囲から外れた。
      vi.spyOn(column, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 200, 600, 560))
      let headerHeight = 150
      vi.spyOn(header, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 44, 1280, headerHeight))
      act(() => observers.get(header)!())
      // 段は移らずに、列の中を送って別の行を読んでいる。
      column.scrollTop = 40
      scrollPage(false)
      headerHeight = 190
      act(() => observers.get(header)!())
      expect(column.scrollTop).toBe(40)
      expect(row).toHaveFocus()
    })

    it('条件を変えて読み直しているあいだに前の結果の行を開いたり手掛かりへ移ったりしても、新しい調査を済みにしない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      // 新しい結果はまだ返さない（前の結果の行が残っている）。
      fireEvent.click(destination('件数の推移を見る'))
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      expect(isDone(2)).toBe(false)
      expect(isDone(3)).toBe(false)
      await answer(1)
      expect(isDone(2)).toBe(false)
      expect(isDone(3)).toBe(false)
    })

    it('調査の跡があるときに条件を確定すると、応答を待たずに段 2〜4 を要確認にし、済んだ操作と確かめていた行は残す。「更新」では付けない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(destination('件数の推移を見る'))
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      expect(isDone(2)).toBe(true)
      expect(isDone(3)).toBe(true)
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
      await answer(1)
      expect(isDone(2)).toBe(true)
      expect(isDone(3)).toBe(true)

      expect(isStale(2)).toBe(false)
      expect(staleNote()).not.toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      // 下書きの知らせに、要確認にすることと残す跡（表示中の一覧で数えた数）を書く。
      expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent(
        '読み込むと、2〜4 の段の結果（件数の推移・手掛かり・出来事の一覧）が変わり、2・3 の段を「（要確認）」にします。今の調査の跡（強調 0 行・開いた行 1 件）は消しません。',
      )
      expect(isStale(2)).toBe(false)
      loadDraft()
      // 応答を待たずに付ける。段 4 は記録・共有していないので付けない（決定 A）。
      await waitFor(() => expect(harness.calls).toHaveLength(3))
      expect([isStale(2), isStale(3), isStale(4)]).toEqual([true, true, false])
      expect(staleNote()).toHaveTextContent(
        '条件を変えて読み直したため、2・3 の段の結果は前と変わっています。強調・開いた行・手掛かりのタブはそのまま残しています。',
      )
      await answer(2)
      expect(isDone(1)).toBe(true)
      expect(isStale(3)).toBe(true)
      // 前の調査で開いた行は残す。
      expect(await rowButton(/VmPoweredOffEvent/)).toHaveAttribute('aria-expanded', 'true')
      // 要確認の段のうち最も前の段 2 の操作を、済んでいても先に勧める（3.5 の 2）。
      expect(nextText()).toHaveTextContent(/^条件を変えたため、この段の結果が前と変わっています。/)
      // 段 3 の操作をすると、段 3 の要確認だけが外れる。
      fireEvent.click(await rowButton(/CPU 高負荷: 発火/))
      expect([isStale(2), isDone(3), isStale(4)]).toEqual([true, true, false])
      expect(staleNote()).toHaveTextContent('条件を変えて読み直したため、2 の段の結果は前と変わっています。')
    })

    it.each(['この条件で読み込む', '変更を取り消す'])('フォーカスのある「%s」を押して知らせが消えても、フォーカスを読み込みの状態へ移す', async (name) => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      const button = screen.getByRole('button', { name })
      button.focus()
      fireEvent.click(button)
      expect(screen.queryByRole('group', { name: '読み込んでいない条件の変更' })).not.toBeInTheDocument()
      await waitFor(() => expect(within(investigationHeader()).getByRole('status', { name: 'タイムラインの読み込み' })).toHaveFocus())
      if (name === 'この条件で読み込む') await answer(1)
    })

    it('調査の跡が無いときに条件を確定しても、要確認にしない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).not.toHaveTextContent('要確認')
      loadDraft()
      await answer(1)
      expect([isStale(2), isStale(3), isStale(4)]).toEqual([false, false, false])
      expect(staleNote()).not.toBeInTheDocument()
    })

    it('調査の跡の数え方: 絞り込みで一覧から外れた開いた行は数えない', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ items: [...populated().items, configItem] }))
      // イベントの行を開いてから「構成変更」に絞ると、開いた行は表示中の一覧に無い。
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      fireEvent.click(itemFilterButton('構成変更（1）'))
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      const draft = screen.getByRole('group', { name: '読み込んでいない条件の変更' })
      // 段 3 の済み（行を開いた）があるので跡はあるが、開いた行は 0 件と数える。
      expect(draft).toHaveTextContent('今の調査の跡（強調 0 行・開いた行 0 件）は消しません。')
      fireEvent.click(itemFilterButton('すべて（4）'))
      expect(draft).toHaveTextContent('今の調査の跡（強調 0 行・開いた行 1 件）は消しません。')
    })

    it('「更新」と拡大と起点では commitDraft を通らず、要確認を付けない（拡大と起点は 1 行の知らせ）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新' }))
      await answer(1)
      expect(isStale(2) || isStale(3) || isStale(4)).toBe(false)
      const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
      chart.focus()
      fireEvent.keyDown(chart, { key: 'ArrowRight' })
      fireEvent.keyDown(chart, { key: 'Enter' })
      expect(lineNote()).toHaveTextContent(/^拡大した期間で読み直しました。$/)
      expect(within(investigationHeader()).getByText('拡大したため、手掛かりと一覧は新しい期間の結果です。')).toBeInTheDocument()
      await answer(2)
      const alertRow = await rowButton(/CPU 高負荷: 発火/)
      fireEvent.click(alertRow)
      fireEvent.click(within(alertRow.closest('li')!).getByRole('button', { name: 'ここを起点にする' }))
      expect(lineNote()).toHaveTextContent(/^起点を付けて読み直しました。$/)
      expect(within(investigationHeader()).getByText('起点を付けて読み直したため、手掛かりと一覧は新しい起点の結果です。')).toBeInTheDocument()
      await answer(3, populated({ anchor_utc: '2026-03-22T00:30:00Z' }))
      expect(isStale(2) || isStale(3) || isStale(4)).toBe(false)
      expect(staleNote()).not.toBeInTheDocument()
    })

    it('要確認のあとに拡大すると、状態の行は新しく出た拡大の知らせにし、要確認の段と説明は残す（決定 A）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await answer(1)
      expect(isStale(2)).toBe(true)
      expect(lineNote()).toHaveTextContent(/^2・3 の段は要確認です。$/)
      await zoomFirstBucket()
      expect(lineNote()).toHaveTextContent(/^拡大した期間で読み直しました。$/)
      await answer(2)
      // 拡大は段 2 の操作なので段 2 の要確認は外れ、段 3 は残る。説明は「詳しく」に両方入る。
      expect([isStale(2), isStale(3)]).toEqual([false, true])
      expect(lineNote()).toHaveTextContent(/^拡大した期間で読み直しました。$/)
      const header = within(investigationHeader())
      expect(header.getByText('拡大したため、手掛かりと一覧は新しい期間の結果です。')).toBeInTheDocument()
      expect(staleNote()).toHaveTextContent('条件を変えて読み直したため、3 の段の結果は前と変わっています。')
      expect(header.getAllByRole('status').filter((el) => el.textContent?.includes('拡大した期間で読み直しました。')))
        .toEqual([lineNote()])
    })

    it('拡大のあとに条件を確定すると、状態の行は新しく付いた要確認にする（決定 A）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      await zoomFirstBucket()
      await answer(1)
      expect(lineNote()).toHaveTextContent(/^拡大した期間で読み直しました。$/)
      fireEvent.click(screen.getByLabelText('ログ'))
      loadDraft()
      await answer(2)
      expect(lineNote()).toHaveTextContent(/^2・3 の段は要確認です。$/)
      expect(statusLine()).not.toHaveTextContent('拡大した期間で読み直しました。')
      expect(statusLine().textContent).toMatch(/^\d+ 件の出来事を表示しています.*2・3 の段は要確認です。$/)
    })

    it('調査の跡に数える済みは、最後に確定したあとの分だけ（決定 A）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(destination('件数の推移を見る'))
      expect(isDone(2)).toBe(true)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent('要確認')
      loadDraft()
      await answer(1)
      expect([isStale(2), isStale(3)]).toEqual([true, true])
      // 確定のあとは何もしていないので、次の下書きには跡の文を出さず、確定しても要確認を足さない。
      fireEvent.click(screen.getByRole('button', { name: '直近 24 時間' }))
      expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).not.toHaveTextContent('要確認')
    })

    it('段 4 の要確認は、確定の前に今の世代で記録・共有が済んでいたときだけ付ける（決定 A）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:timeline')
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
      const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
      harness.extra.set('/api/incident-timeline/export?', () => new Response('# 調査資料'))
      fireEvent.click(mainExport().getByRole('button', markdownExport))
      await waitFor(() => expect(download).toHaveBeenCalled())
      await waitFor(() => expect(isDone(4)).toBe(true))
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent('2・3・4 の段を「（要確認）」にします。')
      loadDraft()
      await answer(1)
      expect([isStale(2), isStale(3), isStale(4)]).toEqual([true, true, true])
      expect(lineNote()).toHaveTextContent(/^2・3・4 の段は要確認です。$/)
    })

    it('もう絞っている対象で「この対象で絞る」を押しても、跡があるときに段を移らず何もしない（7）', async () => {
      setup()
      window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&entity=vm-a`)
      renderTimeline()
      await answer(0)
      fireEvent.click(destination('出来事の一覧を見る'))
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      const before = currentStepNumber()
      const row = (await rowButton(/VmPoweredOffEvent/)).closest('li')!
      const narrow = within(row).queryAllByRole('button', { name: /この対象で絞る/ })
      expect(narrow.length).toBeGreaterThan(0)
      fireEvent.click(narrow[0])
      expect(currentStepNumber()).toBe(before)
      expect(screen.queryByRole('group', { name: '読み込んでいない条件の変更' })).not.toBeInTheDocument()
    })

    it('件数の推移で拡大したことは、拡大による読み直しのあとも段 2 の「（済み）」に残す', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
      chart.focus()
      fireEvent.keyDown(chart, { key: 'ArrowRight' })
      fireEvent.keyDown(chart, { key: 'Enter' })
      await answer(1)
      expect(isDone(2)).toBe(true)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      // 下書きの期間で読み込むと、拡大は外れることを添える（6.4）。
      expect(screen.getByRole('group', { name: '読み込んでいない条件の変更' })).toHaveTextContent('下書きの期間で読み込むと、拡大は外れます。')
      loadDraft()
      await answer(2)
      // 拡大（調査の跡）があるので要確認にし、期間が変わったので拡大の履歴を消す。
      expect(isStale(2)).toBe(true)
      expect(screen.queryByRole('button', { name: '絞り込み前の期間に戻す' })).not.toBeInTheDocument()
    })

    it('同じ範囲へ拡大して読み直さなかったときも、段 2 の「（済み）」を保ち、要確認は付けない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const zoomFirstBucket = async () => {
        const chart = await screen.findByRole('application', { name: /件数の推移グラフ/ })
        chart.focus()
        fireEvent.keyDown(chart, { key: 'ArrowRight' })
        fireEvent.keyDown(chart, { key: 'Enter' })
      }
      await zoomFirstBucket()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      const { from, to } = harness.calls[1].body
      // 拡大した範囲がちょうど 1 本の棒になる結果を返し、同じ棒を選ぶと同じ範囲になるようにする。
      const data = populated()
      await answer(1, {
        ...data, from_utc: from, to_utc: to,
        bucket_seconds: (Date.parse(to) - Date.parse(from)) / 1000,
        overview: [{ ...data.overview[0], bucket_start_utc: from }],
      })
      expect(isDone(2)).toBe(true)
      await zoomFirstBucket()
      expect(harness.calls).toHaveLength(2)
      expect(isDone(2)).toBe(true)
      expect(isStale(2)).toBe(false)
    })

    const withDetectedPattern = () => {
      const data = populated()
      return { ...data, highlights: { ...data.highlights, detected_patterns: [DETECTED_PATTERN], detected_patterns_total: 1 } }
    }
    const openDirect = (response: unknown = populated()) => async () => {
      setup()
      renderTimeline()
      await answer(0, response)
    }
    const doneCases: [string, number, () => Promise<void>, (() => Promise<void>)?][] = [
      ['「件数の推移を見る」', 2, async () => { fireEvent.click(destination('件数の推移を見る')) }],
      ['マーカーで強調', 2, async () => { fireEvent.click(overviewMarker(/^アラート 6 件/)) }, openDirect(markerResponse())],
      ['「手掛かりを見る」', 2, async () => { fireEvent.click(destination('手掛かりを見る')) }],
      ['手掛かりのタブ', 2, async () => openClueComparison()],
      ['手掛かりのカードから移動', 2, async () => {
        const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
        fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
      }],
      ['手掛かりのカードから移動（行を確かめた）', 3, async () => {
        const signal = screen.getByRole('heading', { name: '最初の兆候' }).parentElement!
        fireEvent.click(within(signal).getByRole('button', { name: /^一覧の行へ移動/ }))
      }],
      ['手掛かりを探すアラーム', 2, async () => {
        fireEvent.change(await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' }), { target: { value: ALARM_ID } })
      }, async () => {
        setupAlarmClues()
        renderTimeline()
        await answer(0)
      }],
      ['「起点付近へ移動」', 3, async () => { fireEvent.click(destination('起点付近へ移動')) }, async () => {
        window.history.replaceState(null, '', `${FIXED_IMPACT_HASH}&anchor=${ANCHOR}`)
        setup()
        renderTimeline()
        await answer(0, populated({ anchor_utc: ANCHOR }))
      }],
      ['行を開く', 3, async () => { fireEvent.click(await rowButton(/VmPoweredOffEvent/)) }],
      ['強調の「次の行」', 3, async () => {
        fireEvent.click(overviewMarker(/^アラート 6 件/))
        expect(isDone(3)).toBe(false)
        fireEvent.click(screen.getByRole('button', { name: '次の行' }))
      }, openDirect(markerResponse())],
      ['「影響範囲と変更を見る」（対象あり）', 3, async () => { fireEvent.click(destination('影響範囲と変更を見る')) }, async () => {
        window.history.replaceState(null, '', FIXED_IMPACT_HASH)
        setup()
        renderTimeline()
        await answer(0)
      }],
      ['影響範囲の時点', 3, async () => {
        fireEvent.change(await screen.findByLabelText('影響範囲の時点'), { target: { value: 'end' } })
      }, async () => {
        window.history.replaceState(null, '', FIXED_IMPACT_HASH)
        setup()
        renderTimeline()
        await answer(0)
      }],
      ['チャットへ渡す', 4, async () => {
        fireEvent.click(screen.getByRole('button', { name: 'この範囲をチャットで分析' }))
      }, async () => {
        setup()
        renderTimeline({ onOpenInChat: vi.fn() })
        await answer(0)
      }],
      ['調査資料の出力', 4, async () => {
        vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:timeline')
        vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
        vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
        harness.extra.set('/api/incident-timeline/export?', () => new Response('# 調査資料'))
        fireEvent.click(mainExport().getByRole('button', markdownExport))
        await waitFor(() => expect(mainExport().getByRole('status')).toHaveTextContent('ダウンロードを開始しました'))
      }],
      ['インシデントに追加', 4, async () => {
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, () => jsonResponse({
          added: 1, results: [{ id: 1, result: 'added', link_id: 1 }],
        }))
        harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
        const region = await screen.findByRole('region', { name: '検知した障害パターン' })
        fireEvent.click(within(region).getByRole('button', { name: 'インシデントに追加' }))
        const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
        await dialog.findByRole('option', { name: INCIDENT_TITLE })
        fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
        // 開いただけでは済みにしない。
        expect(isDone(4)).toBe(false)
        fireEvent.click(dialog.getByRole('button', { name: '追加' }))
      }, openDirect(withDetectedPattern())],
      ['スナップショットの保存', 4, async () => {
        harness.extra.set('/api/incident-timeline/snapshots/manual', (_url, init) => init?.method === 'POST'
          ? jsonResponse({
            snapshot_id: '00000000-0000-0000-0000-000000000001',
            operator_note: 'メモ',
            timestamp_utc: '2026-03-22T01:23:45Z',
            build_request_payload: { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z' },
          }, 201)
          : jsonResponse({ items: [], total: 0, limit: 20, offset: 0 }))
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        fireEvent.change(await screen.findByLabelText('運用メモ（必須）'), { target: { value: 'メモ' } })
        const save = screen.getByRole('button', { name: 'スナップショットを保存' })
        await waitFor(() => expect(save).toBeEnabled())
        fireEvent.click(save)
      }],
    ]
    it.each(doneCases)('%s で、段 %s の済んだ操作の鍵が入る', async (_name, step, operate, open = openDirect()) => {
      await open()
      const before = stepButton(step).textContent
      expect(before).not.toMatch(/（済み）$/)
      await operate()
      await waitFor(() => expect(stepButton(step)).toHaveTextContent(/（済み）$/))
    })

    /** 応答を止めておき、テストが好きなときに返す。 */
    const gate = () => {
      let open!: (response: Response) => void
      const response = new Promise<Response>((resolve) => { open = resolve })
      return { response: response as unknown as Response, open }
    }
    /** 条件を変えて読み直す（段 2〜4 の済んだ操作が消える）。 */
    const changeConditions = async () => {
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      await answer(1)
    }
    const pendingCases: [string, () => Promise<() => Promise<void>>, (() => Promise<void>)?][] = [
      ['調査資料の出力', async () => {
        vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:timeline')
        vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
        const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
        const exported = gate()
        harness.extra.set('/api/incident-timeline/export?', () => exported.response)
        fireEvent.click(mainExport().getByRole('button', markdownExport))
        return async () => {
          await act(async () => exported.open(new Response('# 調査資料')))
          await waitFor(() => expect(download).toHaveBeenCalled())
        }
      }],
      ['インシデントに追加', async () => {
        const linked = gate()
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, () => linked.response)
        harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
        const region = await screen.findByRole('region', { name: '検知した障害パターン' })
        fireEvent.click(within(region).getByRole('button', { name: 'インシデントに追加' }))
        const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
        await dialog.findByRole('option', { name: INCIDENT_TITLE })
        fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
        fireEvent.click(dialog.getByRole('button', { name: '追加' }))
        return async () => {
          await act(async () => linked.open(jsonResponse({ added: 1, results: [{ id: 1, result: 'added', link_id: 1 }] })))
          await waitFor(() => expect(dialog.getByRole('status')).toHaveTextContent(/追加しました/))
        }
      }, openDirect(withDetectedPattern())],
      ['スナップショットの保存', async () => {
        const saved = gate()
        let posted = false
        harness.extra.set('/api/incident-timeline/snapshots/manual', (_url, init) => {
          if (init?.method !== 'POST') return jsonResponse({ items: [], total: 0, limit: 20, offset: 0 })
          posted = true
          return saved.response
        })
        fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
        fireEvent.change(await screen.findByLabelText('運用メモ（必須）'), { target: { value: 'メモ' } })
        const save = screen.getByRole('button', { name: 'スナップショットを保存' })
        await waitFor(() => expect(save).toBeEnabled())
        fireEvent.click(save)
        await waitFor(() => expect(posted).toBe(true))
        return async () => {
          await act(async () => saved.open(jsonResponse({
            snapshot_id: '00000000-0000-0000-0000-000000000001',
            operator_note: 'メモ',
            timestamp_utc: '2026-03-22T01:23:45Z',
            build_request_payload: { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z' },
          }, 201)))
          await waitFor(() => expect(screen.getByLabelText('運用メモ（必須）')).toHaveValue(''))
        }
      }],
    ]
    it.each(pendingCases)('%s を始めてから条件を変えると、終わっても新しい調査の段 4 を済みにしない', async (_name, start, open = openDirect()) => {
      await open()
      const finish = await start()
      await changeConditions()
      await finish()
      // 終わったあとの描画を流す。
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
      expect(isDone(4)).toBe(false)
    })
    it.each(pendingCases)('%s の途中で起点付きの URL から入り直すと、新しい調査の段 4 を済みにしない', async (_name, start, open = openDirect()) => {
      await open()
      const finish = await start()
      act(() => {
        window.history.replaceState(null, '', timelineEntryHash({ at: ANCHOR }))
        window.dispatchEvent(new PopStateEvent('popstate'))
      })
      await answer(1, populated({ anchor_utc: ANCHOR }))
      await finish()
      expect(isDone(4)).toBe(false)
    })
    it.each(['出力', 'インシデントに追加'])('表示していない一覧のスナップショットを%sしても、今の調査の段 4 を済みにしない', async (action) => {
      const snapshotId = '00000000-0000-4000-8000-0000000000cc'
      setup({ snapshots: [{
        snapshot_id: snapshotId,
        from: '2026-03-10T00:00:00Z',
        to: '2026-03-10T03:00:00Z',
        operator_note: '別の日のメモ',
        timestamp_utc: '2026-03-10T03:30:00Z',
        build_request_payload: { from: '2026-03-10T00:00:00Z', to: '2026-03-10T03:00:00Z' },
        has_result: true,
      }] })
      renderTimeline()
      await answer(0, populated())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      const row = within(await within(screen.getByRole('region', { name: 'スナップショット' })).findByRole('listitem'))
      if (action === '出力') {
        vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:snapshot')
        vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
        const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
        harness.extra.set(`/api/incident-timeline/snapshots/manual/${snapshotId}/export`, () => new Response('# 調査資料'))
        fireEvent.click(row.getByRole('button', { name: /Markdown で出力/ }))
        await waitFor(() => expect(download).toHaveBeenCalled())
      } else {
        harness.extra.set(`/api/incidents/${INCIDENT_ID}/snapshots`, () => jsonResponse({ added: 1, results: [{ id: snapshotId, result: 'added', link_id: 1 }] }))
        harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
        fireEvent.click(row.getByRole('button', { name: 'インシデントに追加' }))
        const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
        await dialog.findByRole('option', { name: INCIDENT_TITLE })
        fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
        fireEvent.click(dialog.getByRole('button', { name: '追加' }))
        await waitFor(() => expect(dialog.getByRole('status')).toHaveTextContent(/追加しました/))
        expect(await screen.findByRole('list', { name: 'この画面から追加した証跡' })).toHaveTextContent('別の日のメモ')
      }
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
      expect(isDone(4)).toBe(false)
    })
    it('条件を変えて読み直しているあいだに前の結果を書き出しても、新しい調査の段 4 を済みにしない', async () => {
      await openDirect()()
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:timeline')
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
      const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
      harness.extra.set('/api/incident-timeline/export?', () => new Response('# 調査資料'))
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      // 新しい結果はまだ返さない（前の結果が残っている）。
      fireEvent.click(mainExport().getByRole('button', markdownExport))
      await waitFor(() => expect(download).toHaveBeenCalled())
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
      await answer(1)
      expect(isDone(4)).toBe(false)
    })

    it('読み直し中の前の候補を裏付けに追加したら、新しい結果では段 4 を済みにせず証跡を残す', async () => {
      await openDirect(withDetectedPattern())()
      const linked = gate()
      harness.extra.set(`/api/incidents/${INCIDENT_ID}/events`, () => linked.response)
      harness.extra.set('/api/incidents?', () => jsonResponse(INCIDENT_LIST))
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      loadDraft()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      const candidates = within(screen.getByRole('list', { name: '裏付けとして追加する候補' }))
      fireEvent.click(candidates.getByRole('checkbox', { name: /^障害パターン/ }))
      fireEvent.click(screen.getByRole('button', { name: '選んだ 1 件をインシデントに追加' }))
      const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
      await dialog.findByRole('option', { name: INCIDENT_TITLE })
      fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
      fireEvent.click(dialog.getByRole('button', { name: '追加' }))
      await answer(1, emptyViewResponse())
      expect(screen.queryByRole('list', { name: '裏付けとして追加する候補' })).not.toBeInTheDocument()
      await act(async () => linked.open(jsonResponse({ added: 1, results: [{ id: 11, result: 'added', link_id: 1 }] })))
      expect(await screen.findByRole('list', { name: 'この画面から追加した証跡' })).toHaveTextContent(DETECTED_PATTERN.title)
      expect(isDone(4)).toBe(false)
    })
  })

  describe('直近 N 時間の自動更新（Issue #547）', () => {
    const INTERVAL_MS = 5 * 60_000
    /** 前の期間（00:00〜01:00）の終わりより後に始まる、新しい出来事の行。 */
    const NEW_ROW = {
      id: 'event:77', kind: 'event', timestamp_utc: '2026-03-22T01:03:00Z', level: 'warning',
      title: 'HostConnectionLostEvent', detail: 'lost', entity_name: 'esx-new', vcenter_id: VC, vcenter_name: 'vc-main',
      score: 60, count: 1, ref: { event_id: 77, event_type: 'HostConnectionLostEvent' },
    }
    const withNewRow = () => {
      const response = populated({ from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z' })
      return { ...response, items: [...response.items, NEW_ROW], total_items: response.items.length + 1 }
    }
    const tick = async (ms = INTERVAL_MS) => {
      await act(async () => {
        vi.advanceTimersByTime(ms)
      })
    }
    const list = () => screen.getByRole('list', { name: '出来事の一覧' })
    /** ライブ領域は常に置く。中身（「自動更新の知らせ」の区画）は知らせるときだけ出す。 */
    const autoRefreshRegion = () => document.querySelector<HTMLElement>('.timeline-auto-refresh')!
    const noticeSection = () => screen.queryByRole('region', { name: '自動更新の知らせ' })
    const reloadButton = () => within(screen.getByRole('region', { name: '自動更新の知らせ' })).getByRole('button', { name: '今すぐ読み直す' })
    const steps = () => within(investigationSteps()).getAllByRole('button').filter((button) => /^\d /.test(button.textContent ?? ''))
    const anyStale = () => steps().some((button) => /（要確認）/.test(button.textContent ?? ''))
    const panelElement = (active: boolean) => (
      <ThemeProvider><TimeZoneProvider><TimelinePanel onError={onError} active={active} /></TimeZoneProvider></ThemeProvider>
    )

    it('直近 N 時間で操作していなければ、設定の間隔で読み直して新しい出来事を一覧に加え、要確認を付けない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await openFirstRow()
      // 行を開いて閉じると段 3 は済みになる（調査の跡）。閉じたので調査の途中ではない。
      fireEvent.click(await rowButton(/VmPoweredOffEvent/))
      expect(harness.calls).toHaveLength(1)
      await tick(INTERVAL_MS - 1000)
      expect(harness.calls).toHaveLength(1)
      await tick(1000)
      expect(harness.calls).toHaveLength(2)
      // 自動の読み直しでは「読み込み中…」「再集計中…」を出さない（表示の位置を動かさない）。
      expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています')
      await answer(1, withNewRow())
      expect(await within(list()).findByRole('button', { name: /HostConnectionLostEvent/ })).toBeInTheDocument()
      expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('4 件の出来事を表示しています')
      expect(anyStale()).toBe(false)
      expect(noticeSection()).not.toBeInTheDocument()
    })

    it('固定の期間・自動更新オフ・タブを表示していない間・ページが隠れている間は読み直さない', async () => {
      setup()
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z')
      const fixed = renderTimeline()
      await answer(0)
      await tick(INTERVAL_MS * 2)
      expect(harness.calls).toHaveLength(1)
      fixed.unmount()

      setup()
      window.history.replaceState(null, '', '/#/timeline')
      const off = render(
        <AutoRefreshPreferencesContext.Provider value={{
          autoRefreshEnabled: false, setAutoRefreshEnabled: vi.fn(), autoRefreshIntervalMinutes: 5, setAutoRefreshIntervalMinutes: vi.fn(),
        }}>
          {panelElement(true)}
        </AutoRefreshPreferencesContext.Provider>,
      )
      await answer(0)
      await tick(INTERVAL_MS * 2)
      expect(harness.calls).toHaveLength(1)
      off.unmount()

      setup()
      const { rerender } = renderTimeline()
      await answer(0)
      window.history.replaceState(null, '', '/#/events')
      rerender(panelElement(false))
      await tick(INTERVAL_MS * 2)
      expect(harness.calls).toHaveLength(1)
      window.history.replaceState(null, '', '/#/timeline')
      rerender(panelElement(true))
      // 戻ったときは今までどおり 1 回読み直す（自動更新とは別）。
      await answer(1)
      const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
      try {
        await tick(INTERVAL_MS * 2)
        expect(harness.calls).toHaveLength(2)
      } finally {
        visibility.mockRestore()
      }
      await tick(INTERVAL_MS)
      expect(harness.calls).toHaveLength(3)
    })

    it('保存結果の表示中は読み直さない', async () => {
      const SNAPSHOT_ID = '00000000-0000-4000-8000-0000000000bb'
      const viewRequest = {
        from: '2026-03-10T00:00:00Z', to: '2026-03-10T03:00:00Z', vcenter_id: VC, entity: '', anchor: null, min_score: 40,
        sources: ['event', 'alert'], metric_threshold_cpu_pct: 90, metric_threshold_memory_pct: 88,
        metric_threshold_disk_pct: 75, metric_threshold_network_pct: 75, item_limit: 500,
      }
      const item = {
        snapshot_id: SNAPSHOT_ID, from: viewRequest.from, to: viewRequest.to, operator_note: '自動更新のメモ',
        timestamp_utc: '2026-03-10T03:30:00Z', build_request_payload: { from: viewRequest.from, to: viewRequest.to, vcenter_id: VC },
        has_result: true, view_request: viewRequest,
      }
      setup({ snapshots: [item] })
      harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () => jsonResponse({
        ...item, result: populated({ from_utc: viewRequest.from, to_utc: viewRequest.to }),
      }))
      renderTimeline()
      await answer(0, emptyViewResponse())
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '自動更新のメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      await tick(INTERVAL_MS * 2)
      expect(harness.calls).toHaveLength(1)
    })

    it('行を開いている間は一覧を書き換えずに新しい出来事の件数を知らせ、押すと読み直す', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await openFirstRow()
      await tick()
      expect(harness.calls).toHaveLength(2)
      await answer(1, withNewRow())
      const region = autoRefreshRegion()
      expect(region).toHaveAttribute('aria-live', 'polite')
      expect(await within(region).findByText('新しい出来事が 1 件あります。')).toBeInTheDocument()
      const notice = reloadButton()
      expect(within(list()).queryByRole('button', { name: /HostConnectionLostEvent/ })).not.toBeInTheDocument()
      expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています')
      expect(await rowButton(/VmPoweredOffEvent/)).toHaveAttribute('aria-expanded', 'true')

      // 次の間隔でも同じ件数なら、知らせの文を書き換えない（同じ件数を読み上げ直さない）。
      const changed = vi.fn()
      const observer = new MutationObserver(changed)
      observer.observe(region, { childList: true, characterData: true, subtree: true })
      await tick()
      await answer(2, withNewRow())
      await act(async () => {})
      observer.disconnect()
      expect(changed).not.toHaveBeenCalled()

      fireEvent.click(notice)
      expect(harness.calls).toHaveLength(4)
      await answer(3, withNewRow())
      expect(await within(list()).findByRole('button', { name: /HostConnectionLostEvent/ })).toBeInTheDocument()
      expect(noticeSection()).not.toBeInTheDocument()
      // 押したボタンは消えるので、焦点を一覧の見出しへ移す（縮めた見出しの中の状態の行へ移すと、見出しが開いて動く）。
      expect(screen.getByRole('heading', { name: '出来事の一覧' })).toHaveFocus()
      expect(anyStale()).toBe(false)
    })

    it('条件を編集している間（下書きがある間）も一覧を書き換えない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: '直近 6 時間' }))
      await tick()
      await answer(1, withNewRow())
      expect(await within(autoRefreshRegion()).findByText('新しい出来事が 1 件あります。')).toBeInTheDocument()
      expect(within(list()).queryByRole('button', { name: /HostConnectionLostEvent/ })).not.toBeInTheDocument()
    })

    it('自動の読み直しが失敗しても一覧を消さず、alert を出さずに控えめに知らせる', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await tick()
      await waitFor(() => expect(harness.calls.length).toBe(2))
      await act(async () => {
        harness.calls[1].resolve(jsonResponse({ detail: 'boom' }, 500))
      })
      expect(await within(autoRefreshRegion()).findByText(/自動更新に失敗しました/)).toBeInTheDocument()
      expect(within(list()).getByRole('button', { name: /VmPoweredOffEvent/ })).toBeInTheDocument()
      expect(within(investigationHeader()).queryByRole('alert')).not.toBeInTheDocument()
      expect(screen.getByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています')
      // 次の自動の読み直しが成功したら、失敗の知らせを消す。
      await tick()
      await answer(2, withNewRow())
      await waitFor(() => expect(within(autoRefreshRegion()).queryByText(/自動更新に失敗しました/)).not.toBeInTheDocument())
      expect(within(list()).getByRole('button', { name: /HostConnectionLostEvent/ })).toBeInTheDocument()
    })

    it('手の「更新」と重なったら、自動の読み直しの古い応答で新しい結果を上書きしない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await tick()
      expect(harness.calls).toHaveLength(2)
      // 自動の読み直しの応答を待つ間に「更新」を押す。サーバの同時実行数は 1 なので、送るのは前の応答のあと。
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新', exact: true }))
      await answer(1, withNewRow())
      await waitFor(() => expect(harness.calls).toHaveLength(3))
      expect(within(list()).queryByRole('button', { name: /HostConnectionLostEvent/ })).not.toBeInTheDocument()
      const manual = populated()
      await answer(2, { ...manual, items: manual.items.slice(0, 2), total_items: 2 })
      expect(await screen.findByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('2 件の出来事を表示しています')
      expect(within(list()).queryByRole('button', { name: /HostConnectionLostEvent/ })).not.toBeInTheDocument()

      // 手の読み込みを待つ間に間隔が来ても、自動の読み直しは送らない（追い越さない）。
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新', exact: true }))
      await waitFor(() => expect(harness.calls).toHaveLength(4))
      await tick()
      expect(harness.calls).toHaveLength(4)
      await answer(3)
      expect(await screen.findByRole('status', { name: 'タイムラインの読み込み' })).toHaveTextContent('3 件の出来事を表示しています')
    })

    it('書き出し中・ダイアログを開いている間は、裏の読み直しを送らない（集計の枠を取り合わない）', async () => {
      setup()
      harness.extra.set('/api/incident-timeline/export?', () => new Promise<Response>(() => {}) as unknown as Response)
      renderTimeline()
      await answer(0)
      fireEvent.click(mainExport().getByRole('button', markdownExport))
      await tick()
      expect(harness.calls).toHaveLength(1)
    })

    it('スナップショットを保存している間は、裏の読み直しを送らない（保存も同じ集計の枠を使う）', async () => {
      setup()
      harness.extra.set('/api/incident-timeline/snapshots/manual', () => new Promise<Response>(() => {}) as unknown as Response)
      renderTimeline()
      await answer(0)
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.change(await screen.findByLabelText('運用メモ（必須）'), { target: { value: 'memo' } })
      const save = screen.getByRole('button', { name: 'スナップショットを保存' })
      await waitFor(() => expect(save).toBeEnabled())
      fireEvent.click(save)
      act(() => (document.activeElement as HTMLElement | null)?.blur())
      await tick()
      expect(harness.calls).toHaveLength(1)
    })

    it('自動の読み直しが混み合い（503）なら、再試行も失敗の知らせもせず、次の間隔で送る', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await tick()
      expect(harness.calls).toHaveLength(2)
      await act(async () => {
        harness.calls[1].resolve(jsonResponse({ detail: 'busy' }, 503))
      })
      await act(async () => {
        vi.advanceTimersByTime(30_000)
      })
      expect(harness.calls).toHaveLength(2)
      expect(autoRefreshRegion()).toBeEmptyDOMElement()
      expect(within(list()).getByRole('button', { name: /VmPoweredOffEvent/ })).toBeInTheDocument()
      await tick(INTERVAL_MS - 30_000)
      expect(harness.calls).toHaveLength(3)
    })

    it('手で読み込んでから間隔が経っていなければ、自動の読み直しを飛ばす', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await tick(INTERVAL_MS - 60_000)
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新', exact: true }))
      await answer(1)
      await tick(60_000)
      expect(harness.calls).toHaveLength(2)
      await tick()
      expect(harness.calls).toHaveLength(3)
    })

    it('「更新」を押して焦点が残ったまま間隔が来ても、一覧に反映する（反映しても残るボタンでは保留しない）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const update = within(investigationHeader()).getByRole('button', { name: '更新', exact: true })
      act(() => update.focus())
      fireEvent.click(update)
      await answer(1)
      expect(update).toHaveFocus()
      await tick()
      expect(harness.calls).toHaveLength(3)
      await answer(2, withNewRow())
      expect(await within(list()).findByRole('button', { name: /HostConnectionLostEvent/ })).toBeInTheDocument()
      expect(noticeSection()).not.toBeInTheDocument()
      expect(update).toHaveFocus()
    })

    it('一覧の行の中のボタンに焦点がある間は、一覧を書き換えずに知らせる（反映で作り直されるため）', async () => {
      setup()
      renderTimeline()
      await answer(0)
      const row = await rowButton(/VmPoweredOffEvent/)
      expect(row).toHaveAttribute('aria-expanded', 'false')
      act(() => row.focus())
      await tick()
      await answer(1, withNewRow())
      expect(await within(autoRefreshRegion()).findByText('新しい出来事が 1 件あります。')).toBeInTheDocument()
      expect(within(list()).queryByRole('button', { name: /HostConnectionLostEvent/ })).not.toBeInTheDocument()
      expect(row).toHaveFocus()
    })

    it('値を選ぶ部品（select）に焦点がある間は、一覧を書き換えずに知らせる', async () => {
      setup()
      renderTimeline()
      await answer(0)
      act(() => screen.getByRole('combobox', { name: '並び順' }).focus())
      await tick()
      await answer(1, withNewRow())
      expect(await within(autoRefreshRegion()).findByText('新しい出来事が 1 件あります。')).toBeInTheDocument()
      expect(within(list()).queryByRole('button', { name: /HostConnectionLostEvent/ })).not.toBeInTheDocument()
    })

    it('一部だけの一覧でも、窓がずれて古い行が外れただけなら知らせない', async () => {
      setup()
      renderTimeline()
      await answer(0, populated({ truncated: true, total_items: 900 }))
      await openFirstRow()
      await tick()
      const shifted = populated({ from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z', truncated: true, total_items: 880 })
      await answer(1, shifted)
      await act(async () => {})
      expect(noticeSection()).not.toBeInTheDocument()
    })

    it('自動で反映したとき、影響範囲の時点の選択・構成の差分・負荷の高い VM・アラームの選択欄を消さず、読み込み中の文を出さない', async () => {
      setup()
      let stall = false
      const later = (make: (url: string) => Response) => (url: string) =>
        (stall ? new Promise<Response>(() => {}) : make(url)) as unknown as Response
      harness.extra.set('/api/inventory/impact?', later((url) => jsonResponse({
        target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-10' },
        at: new URL(url, window.location.origin).searchParams.get('at'), status: 'unknown_target', recorded_since: null,
        last_success_at: null, observed_before: null, observed_after: null, groups: [],
      })))
      harness.extra.set('/api/inventory/config-diffs?', later(() => jsonResponse(configDiffResponse())))
      harness.extra.set('/api/inventory/top-vms?', later(() => jsonResponse({ host_moid: 'host-10', is_host: true, host_peaks: [], metrics: [] })))
      harness.extra.set('/api/alarms/history', later(() => alarmHistoryResponse()))
      window.history.replaceState(null, '', `/#/timeline?vcenter_id=${VC}&entity_moid=host-10`)
      renderTimeline()
      const noSignal = (response: ReturnType<typeof populated>) => ({ ...response, highlights: { ...response.highlights, first_signal: null } })
      await answer(0, noSignal(populated()))
      await screen.findByText('この対象の関係の記録がありません。')
      const select = screen.getByLabelText('影響範囲の時点')
      fireEvent.change(select, { target: { value: 'end' } })
      await configSection().findByText('VM の構成・CPU の数: 2 → 4')
      await screen.findByRole('region', { name: '負荷の高い VM' })
      await screen.findByRole('combobox', { name: '手掛かりを探すアラーム' })
      await act(async () => {})

      stall = true
      await tick()
      await answer(1, noSignal(withNewRow()))
      expect(await within(list()).findByRole('button', { name: /HostConnectionLostEvent/ })).toBeInTheDocument()
      await act(async () => {})
      expect(select).toHaveValue('end')
      expect(screen.getByText('この対象の関係の記録がありません。')).toBeInTheDocument()
      expect(screen.queryByText('影響範囲を読み込み中…')).not.toBeInTheDocument()
      expect(configSection().getByRole('status')).not.toHaveTextContent('更新中')
      expect(configSection().getByText('VM の構成・CPU の数: 2 → 4')).toBeInTheDocument()
      expect(screen.getByRole('region', { name: '負荷の高い VM' })).toBeInTheDocument()
      expect(screen.getByRole('combobox', { name: '手掛かりを探すアラーム' })).toBeInTheDocument()
    })

    it('自動で反映したあとも、利用者が替えた時点と手の「更新」では今までどおり読み込み中・更新中を出す', async () => {
      setup()
      let stall = false
      const later = (make: (url: string) => Response) => (url: string) =>
        (stall ? new Promise<Response>(() => {}) : make(url)) as unknown as Response
      harness.extra.set('/api/inventory/impact?', later((url) => jsonResponse({
        target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-10' },
        at: new URL(url, window.location.origin).searchParams.get('at'), status: 'unknown_target', recorded_since: null,
        last_success_at: null, observed_before: null, observed_after: null, groups: [],
      })))
      harness.extra.set('/api/inventory/config-diffs?', later(() => jsonResponse(configDiffResponse())))
      window.history.replaceState(null, '', `/#/timeline?vcenter_id=${VC}&entity_moid=host-10`)
      renderTimeline()
      await answer(0)
      await screen.findByText('この対象の関係の記録がありません。')
      await configSection().findByText('VM の構成・CPU の数: 2 → 4')
      await tick()
      await answer(1, withNewRow())
      await within(list()).findByRole('button', { name: /HostConnectionLostEvent/ })
      await screen.findByText('この対象の関係の記録がありません。')
      await act(async () => {})

      stall = true
      fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'end' } })
      expect(await screen.findByText('影響範囲を読み込み中…')).toBeInTheDocument()
      expect(document.querySelector('.timeline-impact__content')).toHaveAttribute('aria-live', 'polite')

      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新', exact: true }))
      await answer(2, withNewRow())
      expect(await configSection().findByText('構成の差分を更新中…')).toBeInTheDocument()
    })

    it('手の「更新」は今までどおり要確認を付けない', async () => {
      setup()
      renderTimeline()
      await answer(0)
      await openFirstRow()
      fireEvent.click(within(investigationHeader()).getByRole('button', { name: '更新', exact: true }))
      await answer(1, withNewRow())
      expect(await within(list()).findByRole('button', { name: /HostConnectionLostEvent/ })).toBeInTheDocument()
      expect(anyStale()).toBe(false)
    })
  })

  /** 行が今の画面に見えているかを、行の位置で再現する。`scrollPage` でページが動いたことにして測り直させる。 */
  function placeRow(row: HTMLElement, initiallyOnScreen: boolean) {
    let onScreen = initiallyOnScreen
    vi.spyOn(row, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, onScreen ? 400 : 2000, 300, 30))
    const scrollPage = (next: boolean) => {
      onScreen = next
      fireEvent.scroll(document)
    }
    scrollPage(initiallyOnScreen)
    return { scrollPage }
  }

  function formatTimeOnly(iso: string) {
    return new Intl.DateTimeFormat(undefined, { timeStyle: 'medium', timeZone: 'UTC' }).format(new Date(iso))
  }
})
