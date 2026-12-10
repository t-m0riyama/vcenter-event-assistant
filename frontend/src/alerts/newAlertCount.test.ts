/**
 * @vitest-environment happy-dom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DashboardAttention, Me } from '../api/schemas'
import {
  attentionQuery,
  beginNewAlertsView,
  ingestAttention,
  NEW_ALERT_SEEN_KEY,
  NEW_ALERTS_SEEN_EVENT,
  newAlertScopeOf,
  resetNewAlertCountForTests,
  type NewAlertScope,
} from './newAlertCount'

type Fired = NonNullable<DashboardAttention['new_fired']>['items'][number]
type Alarm = NonNullable<DashboardAttention['new_red_alarms']>['items'][number]

const SCOPE: NewAlertScope = { user: 'user:u1', session: 'session:u1:s1' }

function fired(id: number): Fired {
  return {
    id, rule_id: 1, rule_name: `rule-${id}`, rule_type: 'metric_threshold', alert_level: 'critical',
    context_key: `ctx-${id}`, occurred_at: '2026-12-10T01:00:00Z', vcenter_id: 'vc-1', entity_moid: 'host-1',
    entity_name: 'esx-01', scope_name: null,
  }
}

function alarm(id: string, seen: string): Alarm {
  return {
    id, vcenter_id: 'vc-1', alarm_name: 'Host connection lost', entity_name: 'esx-02',
    entity_moid: 'host-2', triggered_at: '2026-12-10T00:59:00Z', first_seen_at: seen,
  }
}

function attention(
  latestId: number | null | undefined, latestAlarm: string | null | undefined,
  newFired?: Fired[], newAlarms?: Alarm[], totals: { fired?: number; alarms?: number } = {},
): DashboardAttention {
  return {
    notable_events_last_24h: 0,
    firing_alerts: 0,
    ...(latestId === undefined ? {} : { latest_fired_history_id: latestId }),
    ...(latestAlarm === undefined ? {} : { latest_alarm_seen_at: latestAlarm }),
    new_fired: newFired ? { total: totals.fired ?? newFired.length, items: newFired } : null,
    new_red_alarms: newAlarms ? { total: totals.alarms ?? newAlarms.length, items: newAlarms } : null,
  }
}

function query(): URLSearchParams {
  return new URLSearchParams(attentionQuery().slice(1))
}

/** 今の基準で問い合わせ、応答を取り込む（送った基準と応答を組にする） */
function poll(att: DashboardAttention) {
  return ingestAttention(att, attentionQuery())
}

function seenStored(): { historyId: number; alarmsAt: string | null } | null {
  const raw = localStorage.getItem(NEW_ALERT_SEEN_KEY)
  return raw ? (JSON.parse(raw) as { value: { historyId: number; alarmsAt: string | null } }).value : null
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  resetNewAlertCountForTests(SCOPE)
})

afterEach(() => {
  resetNewAlertCountForTests(null)
  vi.restoreAllMocks()
})

describe('基準と問い合わせ', () => {
  it('最初の応答で基準を取り、開く前からある行は数えない。時刻の基準はサーバーの文字列のまま送る', () => {
    expect(attentionQuery()).toBe('')
    expect(poll(attention(5, '2026-12-10T00:00:00.123456Z'))).toMatchObject({ count: 0, baseline: true })
    expect(query().get('fired_after_id')).toBe('5')
    expect(query().get('red_alarms_after')).toBe('2026-12-10T00:00:00.123456Z')
  })

  it('行が 1 つも無いときの基準は 0 と最古の時刻', () => {
    poll(attention(null, null))
    expect(query().get('fired_after_id')).toBe('0')
    expect(query().get('red_alarms_after')).toBe('1970-01-01T00:00:00Z')
  })

  it('持ち主が無い間（ログアウト）は基準を付けず、数えない', () => {
    resetNewAlertCountForTests(null)
    expect(poll(attention(5, null)).count).toBe(0)
    expect(attentionQuery()).toBe('')
    expect(sessionStorage.length).toBe(0)
  })

  it('読み直しても（タブの中の控えが消えても）基準と件数は残る', () => {
    poll(attention(5, null))
    expect(poll(attention(7, null, [fired(7), fired(6)], [])).count).toBe(2)
    resetNewAlertCountForTests(SCOPE)
    expect(query().get('fired_after_id')).toBe('5')
    expect(poll(attention(7, null, [fired(7), fired(6)], [])).count).toBe(2)
  })
})

describe('利用者ごとの記憶（指摘 5）', () => {
  it('認証が無効なら 1 人、有効なら利用者の id とセッションで分ける', () => {
    const me = { auth_enabled: true, username: 'a', display_name: null, role: 'viewer', realm: 'local', can_change_password: true }
    expect(newAlertScopeOf({ ...me, principal_id: 'u1:s1' } as Me)).toEqual({ user: 'user:u1', session: 'session:u1:s1' })
    expect(newAlertScopeOf({ ...me, principal_id: null } as Me)).toBeNull()
    expect(newAlertScopeOf({ ...me, auth_enabled: false } as Me)).toEqual({ user: 'auth-disabled', session: 'auth-disabled' })
  })

  it('同じタブでログインし直すと（セッションが変わる）、基準を取り直し、ログアウトしていた間の発火を数えない', () => {
    poll(attention(5, null))
    resetNewAlertCountForTests({ user: 'user:u1', session: 'session:u1:s2' })
    expect(attentionQuery()).toBe('')
    expect(poll(attention(9, null, [fired(9)], [])).baseline).toBe(true)
    expect(query().get('fired_after_id')).toBe('9')
  })

  it('別の利用者は、前の利用者の見た記憶を使わない', () => {
    poll(attention(5, null))
    poll(attention(8, null, [fired(8)], []))
    beginNewAlertsView('fired')(true)
    expect(query().get('fired_after_id')).toBe('8')
    // 同じブラウザで u2 がログインし、基準 6 を取る。u1 の見た記憶（8）は読まない
    resetNewAlertCountForTests({ user: 'user:u2', session: 'session:u2:s1' })
    poll(attention(6, null))
    expect(query().get('fired_after_id')).toBe('6')
    expect(poll(attention(8, null, [fired(8), fired(7)], [])).count).toBe(2)
  })
})

describe('巻き戻し（指摘 1）', () => {
  it('ほかのタブの古い応答では、共有の見た記憶を戻さない', () => {
    poll(attention(5, null))
    // タブ B は、見た記憶が 9 のときに問い合わせを送った
    poll(attention(9, null, [fired(9)], []))
    beginNewAlertsView('fired')(true)
    const sentByB = attentionQuery()
    expect(new URLSearchParams(sentByB.slice(1)).get('fired_after_id')).toBe('9')
    // タブ A が行 10 を受けて、見た記憶を 10 にした
    poll(attention(10, null, [fired(10)], []))
    beginNewAlertsView('fired')(true)
    expect(seenStored()).toMatchObject({ historyId: 10 })
    // タブ B に、行 10 の確定より前の応答（最新 9）が届く
    const late = ingestAttention(attention(9, null, [], []), sentByB)
    expect(late).toMatchObject({ stale: true, rolledBackTo: null })
    expect(seenStored()).toMatchObject({ historyId: 10 })
    expect(query().get('fired_after_id')).toBe('10')
  })

  it('項目の無い古いサーバーの応答では、記憶を戻さない', () => {
    poll(attention(50, null))
    const old = poll(attention(undefined, undefined))
    expect(old).toMatchObject({ count: 0, rolledBackTo: null })
    expect(query().get('fired_after_id')).toBe('50')
  })

  it('最新の発火の id が送った基準より小さい（DB の作り直し）ときだけ、記憶をその id まで戻して問い合わせ直す', () => {
    poll(attention(50, null))
    poll(attention(52, null, [fired(52)], []))
    beginNewAlertsView('fired')(true)
    const r = poll(attention(3, null, [], []))
    expect(r).toMatchObject({ stale: true, rolledBackTo: 3 })
    expect(query().get('fired_after_id')).toBe('3')
    expect(seenStored()).toMatchObject({ historyId: 3 })
    expect(poll(attention(4, null, [fired(4)], [])).count).toBe(1)
  })
})

describe('入った直後の件数（指摘 2）', () => {
  it('見た記憶が進んだ後に届いた、前の基準の応答の件数は使わず、問い合わせ直す', () => {
    poll(attention(5, null))
    const sentBefore = attentionQuery()
    expect(poll(attention(8, null, [fired(8), fired(7), fired(6)], [])).count).toBe(3)
    beginNewAlertsView('fired')(true)
    const late = ingestAttention(attention(8, null, [fired(8), fired(7), fired(6)], []), sentBefore)
    expect(late).toMatchObject({ count: null, stale: true })
    expect(poll(attention(8, null, [], [])).count).toBe(0)
  })
})

describe('見たことにする時点（指摘 3）', () => {
  it('読み始めた後に届いた行は見たことにしない', () => {
    poll(attention(5, null))
    poll(attention(6, null, [fired(6)], []))
    const done = beginNewAlertsView('fired')
    expect(poll(attention(7, null, [fired(7), fired(6)], [])).count).toBe(2)
    done(true)
    expect(query().get('fired_after_id')).toBe('6')
    expect(poll(attention(7, null, [fired(7)], [])).count).toBe(1)
  })

  it('パネルを表示していないか、ページが隠れていれば見たことにしない', () => {
    poll(attention(5, null))
    poll(attention(6, null, [fired(6)], []))
    beginNewAlertsView('fired')(false)
    expect(seenStored()).toBeNull()
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    beginNewAlertsView('fired')(true)
    expect(seenStored()).toBeNull()
  })

  it('通知履歴（発火したアラート）を見ても、重大アラームの件数は残す', () => {
    poll(attention(5, '2026-12-10T00:00:00Z'))
    const items = [alarm('a1', '2026-12-10T00:02:00Z')]
    expect(poll(attention(6, '2026-12-10T00:02:00Z', [fired(6)], items)).count).toBe(2)
    beginNewAlertsView('fired')(true)
    expect(poll(attention(6, '2026-12-10T00:02:00Z', [], items)).count).toBe(1)
    beginNewAlertsView('alarms')(true)
    expect(poll(attention(6, '2026-12-10T00:02:00Z', [], items)).count).toBe(0)
  })

  it('見たことにしたら、同じタブにイベントで知らせる', () => {
    const listener = vi.fn()
    window.addEventListener(NEW_ALERTS_SEEN_EVENT, listener)
    poll(attention(5, null))
    poll(attention(6, null, [fired(6)], []))
    beginNewAlertsView('fired')(true)
    beginNewAlertsView('fired')(true)
    window.removeEventListener(NEW_ALERTS_SEEN_EVENT, listener)
    expect(listener).toHaveBeenCalledTimes(1)
  })
})

describe('後から確定した重大アラーム（指摘 7）', () => {
  it('見た記憶の時刻から 5 分遡って問い合わせ、遡った幅で既に見た区間は id で除く', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const a1 = alarm('a1', '2026-12-10T00:02:00Z')
    expect(poll(attention(null, '2026-12-10T00:02:00Z', [], [a1])).count).toBe(1)
    beginNewAlertsView('alarms')(true)
    // 遡ると基準より前になるので、基準そのものを送る
    expect(query().get('red_alarms_after')).toBe('2026-12-10T00:00:00Z')
    // 基準と見た時刻の間に、後から確定した区間 a2
    const a2 = alarm('a2', '2026-12-10T00:01:00Z')
    expect(poll(attention(null, '2026-12-10T00:02:00Z', [], [a1, a2])).count).toBe(1)
  })

  it('遡る幅は見た記憶の時刻から 5 分で、それより前の区間は数えない', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const a1 = alarm('a1', '2026-12-10T00:10:00Z')
    poll(attention(null, '2026-12-10T00:10:00Z', [], [a1]))
    beginNewAlertsView('alarms')(true)
    expect(query().get('red_alarms_after')).toBe('2026-12-10T00:05:00.000Z')
    const late = alarm('late', '2026-12-10T00:07:00Z')
    expect(poll(attention(null, '2026-12-10T00:10:00Z', [], [a1, late])).count).toBe(1)
  })
})
