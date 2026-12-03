import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { useAlarmIntervals, type AlarmIntervalsScope } from './useAlarmIntervals'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
beforeEach(() => vi.resetAllMocks())

const page = (id: string) => ({ items: [{ id }], next_cursor: null, red_count: 1, yellow_count: 0 })
// スキーマの検査は items の中身まで見るので、最小の区間を返す
const fullPage = (id: string) => ({
  ...page(id),
  items: [{
    id, vcenter_id: 'vc', vcenter_name: 'vc', alarm_key: 'k', alarm_name: id, alarm_moid: 'a', entity_name: 'e', entity_moid: 'host-1',
    entity_type: 'HostSystem', triggered_at: '2026-01-01T01:00:00Z', last_triggered_at: '2026-01-01T01:00:00Z',
    first_seen_at: '2026-01-01T01:00:00Z', last_seen_at: '2026-01-01T01:10:00Z', ended_at: null, end_reason: null, gap_count: 0,
    max_severity: 'red', last_severity: 'red', acknowledged: null, state: 'open',
  }],
})
const scope = (overrides: Partial<AlarmIntervalsScope> = {}): AlarmIntervalsScope => ({
  vcenterId: 'vc-a', entityMoid: null, period: { from: '2026-01-01T01:00:00Z', to: '2026-01-01T02:00:00Z' }, loading: false, active: true,
  ...overrides,
})

it('keeps the previous lanes while the same scope reloads, but not after the scope changes', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(fullPage('first'))
  const { result, rerender } = renderHook((props: AlarmIntervalsScope) => useAlarmIntervals(props), { initialProps: scope() })
  await waitFor(() => expect(result.current.lastData?.items[0].id).toBe('first'))
  // 同じ範囲の読み直し（本体の読み込み中は要求しない）: 前の帯を出し続ける
  rerender(scope({ loading: true }))
  expect(result.current.data).toBeNull()
  expect(result.current.lastData?.items[0].id).toBe('first')
  // 別の vCenter に切り替えた: 新しい応答が届くまで、前の vCenter の帯は出さない
  let resolve: (value: unknown) => void = () => {}
  vi.mocked(apiGet).mockReturnValueOnce(new Promise((r) => { resolve = r }))
  rerender(scope({ vcenterId: 'vc-b', loading: true }))
  expect(result.current.lastData).toBeNull()
  rerender(scope({ vcenterId: 'vc-b' }))
  expect(result.current.lastData).toBeNull()
  resolve(fullPage('second'))
  await waitFor(() => expect(result.current.lastData?.items[0].id).toBe('second'))
})
