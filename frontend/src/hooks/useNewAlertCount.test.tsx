/**
 * @vitest-environment happy-dom
 */
import { renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DashboardAttention } from '../api/schemas'
import { attentionQuery, resetNewAlertCountForTests } from '../alerts/newAlertCount'
import { writeDesktopNotificationEnabled } from '../alerts/newAlertNotice'
import type { AttentionResponse } from './useAttentionStatus'
import { useNewAlertCount } from './useNewAlertCount'

type Fired = NonNullable<DashboardAttention['new_fired']>['items'][number]

const SCOPE = { user: 'user:u1', session: 'session:u1:s1' }

function fired(id: number): Fired {
  return {
    id, rule_id: 1, rule_name: `rule-${id}`, rule_type: 'metric_threshold', alert_level: 'critical',
    context_key: `ctx-${id}`, occurred_at: '2026-12-10T01:00:00Z', vcenter_id: 'vc-1', entity_moid: 'host-1',
    entity_name: 'esx-01', scope_name: null,
  }
}

/** 発火の時刻を返さない（id だけで比べる）サーバーの応答 */
function attention(latestId: number, rows?: Fired[]): DashboardAttention {
  return {
    notable_events_last_24h: 0,
    firing_alerts: 0,
    latest_fired_history_id: latestId,
    latest_alarm_seen_at: null,
    new_fired: rows ? { total: rows.length, items: rows } : null,
    new_red_alarms: null,
  }
}

const created: string[] = []
class FakeNotification {
  static permission: NotificationPermission = 'granted'
  static requestPermission = vi.fn()
  onclick: (() => void) | null = null
  close = vi.fn()
  constructor(title: string) {
    created.push(title)
  }
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  resetNewAlertCountForTests(SCOPE)
  created.length = 0
  vi.stubGlobal('Notification', FakeNotification)
  vi.stubGlobal('isSecureContext', true)
  writeDesktopNotificationEnabled(true)
})

afterEach(() => {
  resetNewAlertCountForTests(null)
  vi.unstubAllGlobals()
})

describe('useNewAlertCount', () => {
  /** フックに応答を順に渡す。`query` を省くと、今の基準（App が送るのと同じ）を付けた応答にする */
  function setup() {
    const refresh = vi.fn()
    const { result, rerender } = renderHook(
      ({ response }: { response: AttentionResponse | null }) => useNewAlertCount({ attention: null, response, refresh }, vi.fn()),
      { initialProps: { response: null } },
    )
    const deliver = (att: DashboardAttention, query: string = attentionQuery()) => {
      rerender({ response: { attention: att, query } })
      return result.current
    }
    return { deliver, refresh }
  }

  it('DB の作り直しで id が巻き戻ったら（古い応答として問い合わせ直すときも）知らせた記憶を戻し、使い回された小さい id の発火を知らせる', () => {
    const { deliver, refresh } = setup()
    deliver(attention(50))
    expect(deliver(attention(52, [fired(52)]))).toBe(1)
    expect(created).toEqual(['アラートが発火しました: rule-52'])

    // 送った基準（52）より最新の id が小さい応答。件数は使わず問い合わせ直す
    const sent = attentionQuery()
    deliver(attention(3, []), sent)
    expect(refresh).toHaveBeenCalledTimes(1)
    // 問い合わせ直した応答（基準は戻した 3）
    expect(deliver(attention(3, []))).toBe(0)
    // 使い回された小さい id の発火は、件数で数え、通知も出す
    expect(deliver(attention(4, [fired(4)]))).toBe(1)
    expect(created).toEqual(['アラートが発火しました: rule-52', 'アラートが発火しました: rule-4'])
  })
})
