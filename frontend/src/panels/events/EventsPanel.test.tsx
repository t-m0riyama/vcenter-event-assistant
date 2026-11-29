import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EventsPanel } from './EventsPanel'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { AT, INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { apiGet, apiPost } from '../../api'

vi.mock('../../api', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiPut: vi.fn(), apiDelete: vi.fn() }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({
  useAutoRefreshPreferences: () => ({ autoRefreshEnabled: false, autoRefreshIntervalMinutes: 1 }),
}))

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'

const base = {
  vcenter_id: VC, severity: 'warning', notable_score: 50, message: 'メッセージ',
  user_comment: null, notable_tags: [], user_name: null, entity_type: null,
}

function show() {
  return render(
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
      <EventsPanel onError={vi.fn()} />
    </TimeZoneContext.Provider>,
  )
}

function linkParams(link: HTMLElement) {
  return new URLSearchParams(link.getAttribute('href')!.split('?')[1])
}

afterEach(() => {
  window.history.replaceState(null, '', '/')
})

beforeEach(() => {
  window.history.replaceState(null, '', '/')
  vi.clearAllMocks()
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/vcenters')) return []
    return {
      total: 2,
      items: [
        { ...base, id: 1, event_type: 'HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z', entity_name: 'esx01', entity_moid: 'host-10' },
        { ...base, id: 2, vcenter_id: VC2, event_type: 'VmPoweredOffEvent', occurred_at: '2026-10-03T02:00:00Z', entity_name: null, entity_moid: 'vm-20' },
      ],
    }
  })
})

it('最小スコアの初期値は 10 で、一覧は min_score=10 で取得する', async () => {
  show()
  expect(screen.getByRole('spinbutton', { name: '最小スコア' })).toHaveValue(10)
  await screen.findByText('HostConnectionLostEvent')
  const eventPath = vi.mocked(apiGet).mock.calls
    .map(([path]) => path)
    .find((path) => path.startsWith('/api/events'))
  expect(eventPath).toContain('min_score=10')
})

it('相関リンクで開き直すと最小スコアは 10 に戻る', async () => {
  show()
  const input = screen.getByRole('spinbutton', { name: '最小スコア' })
  fireEvent.change(input, { target: { value: '40' } })
  expect(input).toHaveValue(40)
  act(() => {
    window.history.replaceState(
      null,
      '',
      `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`,
    )
    window.dispatchEvent(new HashChangeEvent('hashchange'))
  })
  expect(screen.getByRole('spinbutton', { name: '最小スコア' })).toHaveValue(10)
})

describe('タイムラインで見る', () => {
  it('行の発生時刻・vCenter・対象（entity_name）で開くリンクを置く', async () => {
    show()
    const link = await screen.findByRole('link', { name: /^esx01（.*1:00:00.*）をタイムラインで見る$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-10-03T01:00:00.000Z')
    expect(p.get('from')).toBe('2026-10-03T00:30:00.000Z')
    expect(p.get('to')).toBe('2026-10-03T01:30:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity')).toBe('esx01')
    expect(p.get('entity_moid')).toBe('host-10')
  })

  it('名前が無い行は moid を渡し、リンクの名前には event_type を使う', async () => {
    show()
    const link = await screen.findByRole('link', { name: /^VmPoweredOffEvent（.*2:00:00.*）をタイムラインで見る$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-10-03T02:00:00.000Z')
    expect(p.get('from')).toBe('2026-10-03T01:30:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC2)
    expect(p.get('entity_moid')).toBe('vm-20')
    expect(p.has('entity')).toBe(false)
  })

  it('「前後5分のログ」のリンクの隣（同じ操作の場所）に置く', async () => {
    show()
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    expect(within(row).getByRole('link', { name: /をタイムラインで見る$/ })).toBeInTheDocument()
    expect(within(row).getByRole('link', { name: '前後5分のログ' })).toBeInTheDocument()
  })
})

it('イベントの追加に元の発生時刻を使う', async () => {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/vcenters')) return []
    if (path.startsWith('/api/incidents')) return INCIDENT_LIST
    return { total: 1, items: [{ ...base, id: 42, event_type: 'HostConnectionLostEvent', occurred_at: AT }] }
  })
  vi.mocked(apiPost).mockResolvedValue({ results: [{ id: 42, result: 'added', link_id: 1 }], added: 1 })
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'インシデントに追加' }))
  const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
  await dialog.findByRole('option', { name: INCIDENT_TITLE })
  fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
  fireEvent.click(dialog.getByRole('button', { name: '追加' }))
  expect(await dialog.findByText('1 件を追加しました')).toBeVisible()
  expect(apiPost).toHaveBeenCalledWith(`/api/incidents/${INCIDENT_ID}/events`, { items: [{ id: 42, occurred_at: AT }] })
})
