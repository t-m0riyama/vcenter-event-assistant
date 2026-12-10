/**
 * @vitest-environment happy-dom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DashboardAttention, Me } from '../api/schemas'
import * as newAlertCount from './newAlertCount'
import {
  attentionQuery,
  beginNewAlertsView,
  ingestAttention,
  NEW_ALERT_BASELINE_KEY,
  NEW_ALERT_SEEN_KEY,
  NEW_ALERTS_KNOWN_EVENT,
  NEW_ALERTS_SEEN_EVENT,
  newAlertScopeOf,
  readCursor,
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

/**
 * サーバーの見立て（ブランチ 2 のレビューの確かめを写したもの）。発火の行（id と発火の時刻）と、開いている
 * 重大の区間を持ち、要求の基準で API と同じく答える（行は 20 件まで、区間の marks は全部）。
 */
class Server {
  fired: { id: number; at: string }[] = []
  alarms: Alarm[] = []
  latestAlarm = '2026-12-10T00:00:00Z'
  /** false なら発火の時刻を返さず、受け取らない（id だけで比べる） */
  withTimes = true
  fire(id: number, at: string) {
    this.fired.push({ id, at })
  }
  answer(q: string): DashboardAttention {
    const p = new URLSearchParams(q.startsWith('?') ? q.slice(1) : '')
    const after = p.get('fired_after_id')
    const afterAt = this.withTimes ? p.get('fired_after_at') : null
    const alarmsAfter = p.get('red_alarms_after')
    const base: DashboardAttention = {
      notable_events_last_24h: 0, firing_alerts: 0,
      latest_fired_history_id: this.fired.length ? Math.max(...this.fired.map((r) => r.id)) : null,
      latest_fired_occurred_at: !this.withTimes ? undefined : this.fired.length
        ? this.fired.reduce((acc, r) => (Date.parse(r.at) > Date.parse(acc) ? r.at : acc), this.fired[0].at)
        : null,
      latest_alarm_seen_at: this.latestAlarm,
    }
    if (after === null) return base
    const f = this.fired
      .filter((r) => r.id > Number(after) || (afterAt !== null && Date.parse(r.at) > Date.parse(afterAt)))
      .sort((a, b) => b.id - a.id)
    const al = this.alarms.filter((a) => Date.parse(a.first_seen_at) > Date.parse(alarmsAfter!))
      .sort((x, y) => Date.parse(y.first_seen_at) - Date.parse(x.first_seen_at))
    return {
      ...base,
      new_fired: { total: f.length, items: f.slice(0, 20).map((r) => ({ ...fired(r.id), occurred_at: r.at })) },
      new_red_alarms: {
        total: al.length, items: al.slice(0, 20), marks: al.map((a) => ({ id: a.id, first_seen_at: a.first_seen_at })),
      },
    }
  }
}

type Mod = typeof newAlertCount

function pollServer(m: Mod, s: Server) {
  const q = m.attentionQuery()
  return m.ingestAttention(s.answer(q), q)
}

/** 2 つのタブ。モジュールの控えは別、localStorage は共有、sessionStorage はタブごと。 */
async function twoTabs() {
  vi.resetModules()
  const a = (await import('./newAlertCount')) as Mod
  vi.resetModules()
  const b = (await import('./newAlertCount')) as Mod
  a.resetNewAlertCountForTests(SCOPE)
  b.resetNewAlertCountForTests(SCOPE)
  const session = { a: {} as Record<string, string>, b: {} as Record<string, string> }
  let current: 'a' | 'b' | null = null
  return (tab: 'a' | 'b'): Mod => {
    if (current !== null) {
      // sessionStorage に置くのは基準だけ
      session[current] = {}
      const v = sessionStorage.getItem(NEW_ALERT_BASELINE_KEY)
      if (v !== null) session[current][NEW_ALERT_BASELINE_KEY] = v
    }
    sessionStorage.clear()
    for (const [k, v] of Object.entries(session[tab])) sessionStorage.setItem(k, v)
    current = tab
    return tab === 'a' ? a : b
  }
}

/** 01:00 から数えた分の時刻 */
const at = (minutes: number) => new Date(Date.parse('2026-12-10T01:00:00Z') + minutes * 60_000).toISOString()

describe('発火の基準は id と時刻の組（Codex の指摘・レビューの指摘 4）', () => {
  it('基準に発火の時刻をサーバーの文字列のまま付け、見たら時刻も進める', () => {
    const s = new Server()
    s.fire(5, '2026-12-10T01:00:00.123456Z')
    pollServer(newAlertCount, s)
    expect(query().get('fired_after_at')).toBe('2026-12-10T01:00:00.123456Z')
    s.fire(6, at(2))
    expect(pollServer(newAlertCount, s).count).toBe(1)
    beginNewAlertsView('fired')(true)
    expect(query().get('fired_after_id')).toBe('6')
    expect(query().get('fired_after_at')).toBe(at(2))
    expect(pollServer(newAlertCount, s).count).toBe(0)
  })

  it('最新の行を消した後の発火が同じ id でも数え、見たら消える', () => {
    const s = new Server()
    s.fire(5, at(0))
    pollServer(newAlertCount, s)
    s.fire(6, at(1))
    pollServer(newAlertCount, s)
    beginNewAlertsView('fired')(true)
    // 行 6 を消し、次の問い合わせの前に、次の発火が id 6 を使い回す
    s.fired = s.fired.filter((r) => r.id !== 6)
    s.fire(6, at(3))
    expect(pollServer(newAlertCount, s).count).toBe(1)
    beginNewAlertsView('fired')(true)
    expect(pollServer(newAlertCount, s).count).toBe(0)
  })

  it('DB の作り直しの後、巻き戻しを受けなかったタブで見ても、その後の発火を数える', async () => {
    const use = await twoTabs()
    const s = new Server()
    s.fire(1, at(1))
    s.fire(2, at(2))
    pollServer(use('b'), s) // B の基準 2（先に開いた）
    for (let id = 3; id <= 52; id++) s.fire(id, at(id))
    pollServer(use('a'), s) // A の基準 52
    expect(pollServer(use('b'), s).count).toBe(50)
    use('b').beginNewAlertsView('fired')(true)
    expect(pollServer(use('b'), s).count).toBe(0)
    // DB を作り直し、発火の行は 1..3（時刻はアプリの時計なので先へ進む）
    s.fired = []
    for (let id = 1; id <= 3; id++) s.fire(id, at(100 + id))
    expect(pollServer(use('a'), s).rolledBackTo).toBe(3)
    for (let id = 4; id <= 10; id++) s.fire(id, at(100 + id))
    // 作り直した後の行 1..10 はどれも、見た記憶の時刻より後の発火（どの画面にもまだ出ていない）
    expect(pollServer(use('b'), s).count).toBe(10)
    use('b').beginNewAlertsView('fired')(true)
    s.fire(11, at(111))
    s.fire(12, at(112))
    pollServer(use('a'), s)
    expect(pollServer(use('a'), s).count).toBe(2)
    expect(pollServer(use('b'), s).count).toBe(2)
  })

  it('発火の時刻が無くても、控えは最新の応答の id に置き換え、古い id で見たことにしない', async () => {
    const use = await twoTabs()
    const s = new Server()
    s.withTimes = false
    s.fire(1, at(1))
    s.fire(2, at(2))
    pollServer(use('b'), s)
    for (let id = 3; id <= 52; id++) s.fire(id, at(id))
    pollServer(use('a'), s)
    expect(pollServer(use('b'), s).count).toBe(50)
    use('b').beginNewAlertsView('fired')(true)
    s.fired = []
    for (let id = 1; id <= 3; id++) s.fire(id, at(100 + id))
    expect(pollServer(use('a'), s).rolledBackTo).toBe(3)
    for (let id = 4; id <= 10; id++) s.fire(id, at(100 + id))
    expect(pollServer(use('b'), s).count).toBe(7)
    // B の控えは最新の応答の 10。古い 52 で見ると、その後の行 11・12 を見たことにしてしまう
    use('b').beginNewAlertsView('fired')(true)
    s.fire(11, at(111))
    s.fire(12, at(112))
    pollServer(use('a'), s)
    expect(pollServer(use('a'), s).count).toBe(2)
  })
})

describe('重大アラームが 20 件を超えて一度に現れたとき（レビューの指摘 2）', () => {
  it('行に入らなかった区間も、見たら数えない', () => {
    const s = new Server()
    pollServer(newAlertCount, s)
    for (let i = 0; i < 25; i++) s.alarms.push(alarm(`a${i}`, `2026-12-10T00:01:${String(i).padStart(2, '0')}Z`))
    s.latestAlarm = '2026-12-10T00:01:24Z'
    expect(pollServer(newAlertCount, s).count).toBe(25)
    beginNewAlertsView('alarms')(true)
    expect(pollServer(newAlertCount, s).count).toBe(0)
  })

  it('marks の上限を超えた分は、返った中で最も古い区間より前とみなし、それを見ていれば数えない', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const items = [alarm('a2', '2026-12-10T00:02:00Z'), alarm('a1', '2026-12-10T00:01:00Z')]
    const capped = (): DashboardAttention => ({
      ...attention(null, '2026-12-10T00:02:00Z', [], items),
      new_red_alarms: { total: 600, items, marks: items.map((a) => ({ id: a.id, first_seen_at: a.first_seen_at })) },
    })
    expect(poll(capped()).count).toBe(600)
    beginNewAlertsView('alarms')(true)
    expect(poll(capped()).count).toBe(0)
  })
})

describe('最初の応答を知らせる（レビューの指摘 1）', () => {
  it('このタブで最初に件数を数えた応答で、表示中のパネルに読み直させるイベントを 1 回だけ出す', () => {
    const listener = vi.fn()
    window.addEventListener(NEW_ALERTS_KNOWN_EVENT, listener)
    try {
      poll(attention(5, null)) // 基準を取った応答では出さない
      expect(listener).not.toHaveBeenCalled()
      resetNewAlertCountForTests(SCOPE) // 読み直し
      poll(attention(6, null, [fired(6)], []))
      poll(attention(6, null, [fired(6)], []))
      expect(listener).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener(NEW_ALERTS_KNOWN_EVENT, listener)
    }
  })
})

describe('古いサーバーと壊れた保存の値（レビューの軽い指摘）', () => {
  it('latest_fired_history_id が無い応答では基準を取らない', () => {
    expect(poll(attention(undefined, undefined))).toMatchObject({ count: 0, baseline: false })
    expect(attentionQuery()).toBe('')
    expect(sessionStorage.getItem(NEW_ALERT_BASELINE_KEY)).toBeNull()
  })

  it.each([
    ['読めない時刻', { historyId: 5, alarmsAt: 'garbage', alarms: [] }],
    ['負の id', { historyId: -1, alarmsAt: null, alarms: [] }],
    ['整数でない id', { historyId: 1.5, alarmsAt: null, alarms: [] }],
    ['読めない発火の時刻', { historyId: 5, firedAt: 'x', alarmsAt: null, alarms: [] }],
  ])('%s の保存の値は読まない（基準を取り直し、タブの印を止めない）', (_name, value) => {
    sessionStorage.setItem(NEW_ALERT_BASELINE_KEY, JSON.stringify({ owner: SCOPE.session, value }))
    expect(attentionQuery()).toBe('')
  })

  it('区間の印のうち、時刻が読めないものは捨てる', () => {
    sessionStorage.setItem(NEW_ALERT_BASELINE_KEY, JSON.stringify({
      owner: SCOPE.session,
      value: { historyId: 5, alarmsAt: '2026-12-10T00:00:00Z', alarms: [{ id: 'a', at: 'bad' }, { id: 'b', at: '2026-12-10T00:00:00Z' }] },
    }))
    expect(readCursor('session', NEW_ALERT_BASELINE_KEY, SCOPE.session)?.alarms).toEqual([{ id: 'b', at: '2026-12-10T00:00:00Z' }])
  })
})

describe('時刻をミリ秒より細かい桁まで比べる（Codex の指摘）', () => {
  const T1 = '2026-12-10T01:00:00.123100Z'
  const T2 = '2026-12-10T01:00:00.123900Z'

  function timed(latestId: number, latestAt: string, rows: Fired[] = []): DashboardAttention {
    return { ...attention(latestId, '2026-12-10T00:00:00Z', rows, []), latest_fired_occurred_at: latestAt }
  }

  it('同じミリ秒の中で後の発火を見たら、基準はその時刻まで進む', () => {
    poll(timed(5, T1))
    expect(poll(timed(6, T2, [{ ...fired(6), occurred_at: T2 }])).count).toBe(1)
    beginNewAlertsView('fired')(true)
    expect(query().get('fired_after_at')).toBe(T2)
  })

  it('表記の違い（+00:00 と Z、小数の桁数）でも、後の時刻を取る', () => {
    expect(newAlertCount.compareAt('2026-12-10T01:00:00.1239+00:00', '2026-12-10T01:00:00.123100Z')).toBeGreaterThan(0)
    expect(newAlertCount.compareAt('2026-12-10T10:00:00.5+09:00', '2026-12-10T01:00:00.500000Z')).toBe(0)
    expect(newAlertCount.compareAt('2026-12-10T01:00:00Z', '2026-12-10T01:00:00.000001Z')).toBeLessThan(0)
    expect(newAlertCount.compareAt('2026-12-10T01:00:00', '2026-12-10T01:00:00.000000+00:00')).toBe(0)
    expect(newAlertCount.compareAt(null, '1970-01-01T00:00:00Z')).toBeLessThan(0)
  })

  it('発火の行は、同じミリ秒でも基準より後の時刻なら新しい', () => {
    const cursor = { historyId: 6, firedAt: T1, alarmsAt: null, alarms: [] }
    expect(newAlertCount.isNewFired(cursor, { id: 6, occurred_at: T2 })).toBe(true)
    expect(newAlertCount.isNewFired({ ...cursor, firedAt: T2 }, { id: 6, occurred_at: T1 })).toBe(false)
  })

  it('重大アラームは、同じミリ秒でも基準より後に見えた区間を数える', () => {
    const cursor = { historyId: 0, firedAt: null, alarmsAt: T1, alarms: [] }
    expect(newAlertCount.coversAlarm(cursor, { id: 'a2', first_seen_at: T2 })).toBe(false)
    expect(newAlertCount.coversAlarm({ ...cursor, alarmsAt: T2 }, { id: 'a1', first_seen_at: T1 })).toBe(false)
    expect(
      newAlertCount.coversAlarm({ ...cursor, alarmsAt: T2, alarms: [{ id: 'a1', at: T1 }] }, { id: 'a1', first_seen_at: T1 }),
    ).toBe(true)
  })

  it('同じミリ秒の 2 つの区間を見たら、区間の時刻の基準は後の方', () => {
    poll(attention(5, T1))
    expect(poll(attention(5, T2, [], [alarm('a2', T2)])).count).toBe(1)
    beginNewAlertsView('alarms')(true)
    expect(readCursor('local', NEW_ALERT_SEEN_KEY, SCOPE.user)?.alarmsAt).toBe(T2)
  })
})

describe('保存先が使えないときはメモリの記憶で続ける（Codex の指摘）', () => {
  const denied = () => { throw new DOMException('denied', 'SecurityError') }

  it('sessionStorage に書けなくても、最初の応答の後は基準を付けて問い合わせ、新しい発火を数える', () => {
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(denied)
    expect(poll(attention(5, '2026-12-10T00:00:00Z')).baseline).toBe(true)
    expect(query().get('fired_after_id')).toBe('5')
    expect(poll(attention(6, '2026-12-10T00:00:00Z', [fired(6)], [])).count).toBe(1)
  })

  it('localStorage に書けなくても、見たらそのタブでは件数が消える', () => {
    vi.spyOn(localStorage, 'setItem').mockImplementation(denied)
    poll(attention(5, '2026-12-10T00:00:00Z'))
    expect(poll(attention(6, '2026-12-10T00:00:00Z', [fired(6)], [])).count).toBe(1)
    beginNewAlertsView('fired')(true)
    expect(query().get('fired_after_id')).toBe('6')
  })

  it('保存先が読めないときも、メモリの記憶で続ける', () => {
    vi.spyOn(sessionStorage, 'getItem').mockImplementation(denied)
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(denied)
    poll(attention(5, '2026-12-10T00:00:00Z'))
    expect(query().get('fired_after_id')).toBe('5')
  })

  it('書けるように戻ったら保存先を使い、メモリの古い値を残さない', () => {
    const set = vi.spyOn(localStorage, 'setItem').mockImplementation(denied)
    poll(attention(5, '2026-12-10T00:00:00Z'))
    poll(attention(6, '2026-12-10T00:00:00Z', [fired(6)], []))
    beginNewAlertsView('fired')(true) // メモリに 6
    set.mockRestore()
    poll(attention(7, '2026-12-10T00:00:00Z', [fired(7)], []))
    beginNewAlertsView('fired')(true) // 保存先に 7
    expect(readCursor('local', NEW_ALERT_SEEN_KEY, SCOPE.user)?.historyId).toBe(7)
    // ほかのタブが保存先を進めたら、それを読む（メモリの古い値で隠さない）
    localStorage.setItem(NEW_ALERT_SEEN_KEY, JSON.stringify({ owner: SCOPE.user, value: { historyId: 9, firedAt: null, alarmsAt: null, alarms: [] } }))
    expect(readCursor('local', NEW_ALERT_SEEN_KEY, SCOPE.user)?.historyId).toBe(9)
  })

  it('利用者が替わったら、前の利用者のメモリの記憶を使わない', () => {
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(denied)
    vi.spyOn(localStorage, 'setItem').mockImplementation(denied)
    poll(attention(5, '2026-12-10T00:00:00Z'))
    poll(attention(6, '2026-12-10T00:00:00Z', [fired(6)], []))
    beginNewAlertsView('fired')(true)
    newAlertCount.activateNewAlertScope({ user: 'user:u2', session: 'session:u2:s1' })
    expect(attentionQuery()).toBe('')
    expect(readCursor('local', NEW_ALERT_SEEN_KEY, 'user:u2')).toBeNull()
    expect(poll(attention(6, '2026-12-10T00:00:00Z')).baseline).toBe(true)
    expect(query().get('fired_after_id')).toBe('6')
  })
})
