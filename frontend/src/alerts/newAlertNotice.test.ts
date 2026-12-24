/**
 * @vitest-environment happy-dom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DashboardAttention } from '../api/schemas'
import { attentionQuery, beginNewAlertsView, ingestAttention, readCursor, resetNewAlertCountForTests } from './newAlertCount'
import {
  NEW_ALERT_NOTIFIED_KEY,
  desktopNotificationState,
  noticeFromAttention,
  readDesktopNotificationEnabled,
  showDesktopNotification,
  writeDesktopNotificationEnabled,
} from './newAlertNotice'

type Fired = NonNullable<DashboardAttention['new_fired']>['items'][number]
type Alarm = NonNullable<DashboardAttention['new_red_alarms']>['items'][number]

const SCOPE = { user: 'user:u1', session: 'session:u1:s1' }

function fired(id: number, extra: Partial<Fired> = {}): Fired {
  return {
    id, rule_id: 1, rule_name: `rule-${id}`, rule_type: 'metric_threshold', alert_level: 'critical',
    context_key: `ctx-${id}`, occurred_at: '2026-12-10T01:00:00Z', vcenter_id: 'vc-1', entity_moid: 'host-1',
    entity_name: 'esx-01', scope_name: null, ...extra,
  }
}

function alarm(id: string, seen: string): Alarm {
  return {
    id, vcenter_id: 'vc-1', alarm_name: 'Host connection lost', entity_name: 'esx-02',
    entity_moid: 'host-2', triggered_at: '2026-12-10T00:59:00Z', first_seen_at: seen,
  }
}

function attention(
  latestId: number | null, latestAlarm: string | null,
  newFired?: Fired[], newAlarms?: Alarm[], totals: { fired?: number; alarms?: number } = {},
): DashboardAttention {
  return {
    notable_events_last_24h: 0,
    firing_alerts: 0,
    latest_fired_history_id: latestId,
    latest_alarm_seen_at: latestAlarm,
    new_fired: newFired ? { total: totals.fired ?? newFired.length, items: newFired } : null,
    new_red_alarms: newAlarms ? { total: totals.alarms ?? newAlarms.length, items: newAlarms } : null,
  }
}

/**
 * 今の基準で問い合わせ、件数と通知の両方に取り込む（`useNewAlertCount` と同じ順）。古い応答（`stale`）なら
 * フックと同じく通知を作らない（フックはそこで問い合わせ直す）。
 */
function poll(att: DashboardAttention) {
  const sent = attentionQuery()
  const result = ingestAttention(att, sent)
  if (result.stale) return null
  return noticeFromAttention(att, result)
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  resetNewAlertCountForTests(SCOPE)
})

afterEach(() => {
  resetNewAlertCountForTests(null)
  vi.unstubAllGlobals()
})

describe('知らせの重複', () => {
  it('最初の応答（基準を取る）では知らせない', () => {
    expect(poll(attention(5, null, [fired(5)], []))).toBeNull()
  })

  it('同じ発火は、問い合わせを繰り返しても 1 回だけ知らせる', () => {
    poll(attention(5, null))
    expect(poll(attention(6, null, [fired(6)], []))?.title).toBe('アラートが発火しました: rule-6')
    expect(poll(attention(6, null, [fired(6)], []))).toBeNull()
  })

  it('読み直しても（タブの中の控えが消えても）繰り返さない', () => {
    poll(attention(5, null))
    expect(poll(attention(6, null, [fired(6)], []))).not.toBeNull()
    resetNewAlertCountForTests(SCOPE)
    expect(poll(attention(6, null, [fired(6)], []))).toBeNull()
  })

  it('ほかのタブが知らせた行は知らせない（知らせた記憶を利用者ごとに共有する）', () => {
    poll(attention(5, null))
    expect(poll(attention(6, null, [fired(6)], []))).not.toBeNull()
    // 同じ利用者の別のタブ（別の基準）
    sessionStorage.clear()
    resetNewAlertCountForTests(SCOPE)
    poll(attention(5, null))
    expect(poll(attention(7, null, [fired(7), fired(6)], []))?.title).toBe('アラートが発火しました: rule-7')
  })

  it('見た行は知らせない', () => {
    poll(attention(5, null))
    ingestAttention(attention(6, null, [fired(6)], []), attentionQuery())
    beginNewAlertsView('fired')(true)
    expect(poll(attention(6, null, [fired(6)], []))).toBeNull()
  })

  it('DB の作り直しで記憶を戻したら、知らせた記憶も戻し、戻した後の新しい行を知らせる', () => {
    poll(attention(50, null))
    expect(poll(attention(52, null, [fired(52)], []))).not.toBeNull()
    expect(poll(attention(3, null, [], []))).toBeNull()
    expect(poll(attention(4, null, [fired(4)], []))?.title).toBe('アラートが発火しました: rule-4')
  })

  it('遡った幅で後から確定した重大アラームは知らせ、既に知らせた区間は id で除く', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const a1 = alarm('a1', '2026-12-10T00:02:00Z')
    expect(poll(attention(null, '2026-12-10T00:02:00Z', [], [a1]))?.title).toBe('重大アラーム: Host connection lost')
    const a2 = alarm('a2', '2026-12-10T00:01:00Z')
    const n = poll(attention(null, '2026-12-10T00:02:00Z', [], [a1, a2]))
    expect(n?.tag).toBe('vea-new-alert-0-a2')
    expect(poll(attention(null, '2026-12-10T00:02:00Z', [], [a1, a2]))).toBeNull()
  })
})

describe('発火の時刻と区間の一覧（ブランチ 1 の API）', () => {
  /** 時刻と marks を返すサーバーの応答 */
  function timed(latestId: number, latestAt: string, rows: Fired[]): DashboardAttention {
    return { ...attention(latestId, null, rows, []), latest_fired_occurred_at: latestAt }
  }

  it('最新の行を消して同じ id が使い回されても、後の時刻の発火は知らせる', () => {
    poll(timed(5, '2026-12-10T00:00:00Z', []))
    const first = fired(6, { occurred_at: '2026-12-10T01:00:00Z' })
    expect(poll(timed(6, '2026-12-10T01:00:00Z', [first]))).not.toBeNull()
    expect(poll(timed(6, '2026-12-10T01:00:00Z', [first]))).toBeNull()
    // 行 6 を消し、次の発火に id 6 が使い回された
    const reused = fired(6, { rule_name: 'reused', occurred_at: '2026-12-10T02:00:00Z' })
    expect(poll(timed(6, '2026-12-10T02:00:00Z', [reused]))?.title).toBe('アラートが発火しました: reused')
    expect(poll(timed(6, '2026-12-10T02:00:00Z', [reused]))).toBeNull()
  })

  it('行に出なかった重大アラームの区間も、まとめて知らせたことにし、後で行に出ても繰り返さない', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const at = (i: number) => `2026-12-10T00:01:${String(i).padStart(2, '0')}Z`
    const all = Array.from({ length: 25 }, (_, i) => alarm(`a${i}`, at(i))).reverse() // 新しい順
    const withMarks = (rows: Alarm[], open: Alarm[]): DashboardAttention => {
      const att = attention(null, at(24), [], rows.slice(0, 20), { alarms: open.length })
      return { ...att, new_red_alarms: { ...att.new_red_alarms!, marks: open.map((r) => ({ id: r.id, first_seen_at: r.first_seen_at })) } }
    }
    // marks で全部の数が分かる（行に出ない 5 件も数える）
    expect(poll(withMarks(all, all))?.title).toBe('新しいアラートが 25 件あります')
    // 新しい 5 件が閉じ、行に出なかった古い 5 件が行に出る
    const rest = all.slice(5)
    expect(poll(withMarks(rest, rest))).toBeNull()
  })
})

describe('時刻の精度と保存先（Codex の指摘）', () => {
  const T1 = '2026-12-10T01:00:00.123100Z'
  const T2 = '2026-12-10T01:00:00.123900Z'

  it('同じミリ秒の中の発火と区間は、後の時刻を知らせた記憶にする（行の順によらない）', () => {
    poll({ ...attention(5, '2026-12-10T00:00:00Z'), latest_fired_occurred_at: '2026-12-10T00:00:00Z' })
    const rows = [fired(6, { occurred_at: T1 }), fired(7, { occurred_at: T2 })]
    const alarms = [alarm('a1', T1), alarm('a2', T2)]
    const att = { ...attention(7, T2, rows, alarms), latest_fired_occurred_at: T2 }
    expect(poll(att)).not.toBeNull()
    const notified = readCursor('local', NEW_ALERT_NOTIFIED_KEY, SCOPE.user)
    expect(notified?.firedAt).toBe(T2)
    expect(notified?.alarmsAt).toBe(T2)
  })

  it('localStorage に書けなくても、そのタブでは同じ発火を繰り返し知らせない', () => {
    vi.spyOn(localStorage, 'setItem').mockImplementation(() => { throw new DOMException('quota', 'QuotaExceededError') })
    poll(attention(5, null))
    expect(poll(attention(6, null, [fired(6)], []))).not.toBeNull()
    expect(poll(attention(6, null, [fired(6)], []))).toBeNull()
  })
})

describe('行に出ない新しい行（PR #665 の Codex の指摘）', () => {
  const at = (sec: number) => `2026-12-10T00:01:${String(sec).padStart(2, '0')}Z`
  /** marks を付けた重大アラームの応答。行は first_seen_at の新しい順に 20 件まで（サーバーと同じ） */
  function alarmsWithMarks(latest: string, open: Alarm[]): DashboardAttention {
    const sorted = [...open].sort((x, y) => (x.first_seen_at < y.first_seen_at ? 1 : -1))
    const att = attention(null, latest, [], sorted.slice(0, 20), { alarms: open.length })
    return { ...att, new_red_alarms: { ...att.new_red_alarms!, marks: sorted.map((r) => ({ id: r.id, first_seen_at: r.first_seen_at })) } }
  }

  it('知らせた区間が 20 件開いたまま、遡る窓の中の古い区間が後から確定したら、件数だけで知らせて繰り返さない', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const notified = Array.from({ length: 20 }, (_, i) => alarm(`a${i}`, at(30 + i)))
    expect(poll(alarmsWithMarks(at(49), notified))?.title).toBe('新しいアラートが 20 件あります')
    // 知らせた 20 件より前の時刻の区間が後から確定した。行（新しい順に 20 件）には出ず、marks にだけ出る
    const late = alarm('late', at(10))
    const n = poll(alarmsWithMarks(at(49), [...notified, late]))
    expect(n).not.toBeNull()
    expect(n!.title).toBe('新しいアラートが 1 件あります')
    expect(n!.body).toBe('概要の「対処が必要なもの」で確認できます')
    expect(n!.hash).toBe('#/summary')
    expect(n!.tag).toBe('vea-new-alert-0-late')
    expect(poll(alarmsWithMarks(at(49), [...notified, late]))).toBeNull()
  })

  it('知らせた発火の行が 20 件あり、より前の時刻の発火が後から作られたら、件数だけで知らせて繰り返さない', () => {
    const timed = (latestId: number, rows: Fired[], total: number): DashboardAttention =>
      ({ ...attention(latestId, null, rows, [], { fired: total }), latest_fired_occurred_at: at(49) })
    poll({ ...attention(5, null), latest_fired_occurred_at: '2026-12-10T00:00:00Z' })
    // id 6〜25、時刻は id の順（新しい順に並べる）
    const rows = Array.from({ length: 20 }, (_, i) => fired(25 - i, { occurred_at: at(49 - i) }))
    expect(poll(timed(25, rows, 20))?.title).toBe('新しいアラートが 20 件あります')
    // 配信の順で作る行は id と時刻の順が入れ替わる。id 26 は時刻が最も前で、行（時刻の新しい順に 20 件）に出ない
    const n = poll(timed(26, rows, 21))
    expect(n).not.toBeNull()
    expect(n!.title).toBe('新しいアラートが 1 件以上あります')
    expect(n!.body).toBe('通知履歴で確認できます')
    expect(n!.hash).toBe('#/alerts')
    expect(n!.tag).toBe('vea-new-alert-26-')
    expect(poll(timed(26, rows, 21))).toBeNull()
  })

  it('行に出る新しい行と出ない区間が混ざれば、名前に「ほか」を付けて数に入れる', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const notified = Array.from({ length: 19 }, (_, i) => alarm(`a${i}`, at(30 + i)))
    poll(alarmsWithMarks(at(48), notified))
    const fresh = alarm('fresh', at(50))
    const late = alarm('late', at(10))
    const n = poll(alarmsWithMarks(at(50), [...notified, fresh, late]))!
    expect(n.title).toBe('新しいアラートが 2 件あります')
    expect(n.body).toBe('Host connection lost（esx-02） ほか')
    expect(n.hash).toBe('#/summary')
  })
})

describe('まとめた知らせと行き先', () => {
  it('発火 1 件はルールの名前と対象で、起点付きのタイムラインへ', () => {
    poll(attention(5, null))
    const n = poll(attention(6, null, [fired(6)], []))!
    expect(n.body).toBe('esx-01')
    expect(n.hash).toMatch(/^#\/timeline\?/)
    const params = new URLSearchParams(n.hash.split('?')[1])
    expect(params.get('anchor')).toBe('2026-12-10T01:00:00.000Z')
    expect(params.get('entity_moid')).toBe('host-1')
  })

  it('対象を列に持つ発火は通知の表記を出し、鍵を出さない。リンクは対象で絞る（Issue #576 の PR B1b）', () => {
    poll(attention(5, null))
    const named = poll(attention(6, null, [fired(6, { rule_type: 'event_score', target_label: 'esx-01（vc-1）' })], []))!
    expect(named.body).toBe('esx-01（vc-1）')
    expect(new URLSearchParams(named.hash.split('?')[1]).get('entity')).toBe('esx-01')
    const nameless = poll(attention(7, null, [
      fired(7, { rule_type: 'entity_state', entity_moid: null, entity_name: null, target_label: 'vc-1 の証明書' }),
    ], []))!
    expect(nameless.body).toBe('vc-1 の証明書')
    expect(new URLSearchParams(nameless.hash.split('?')[1]).has('entity')).toBe(false)
    // 表記も名前も無ければ、鍵（UUID 入り）ではなく条件を出す
    const conditionOnly = poll(attention(8, null, [
      fired(8, { rule_type: 'entity_state', entity_moid: null, entity_name: null, condition: 'vcenter_certificate' }),
    ], []))!
    expect(conditionOnly.body).toBe('vcenter_certificate')
  })

  it('重大アラーム 1 件はアラームの名前と対象で、起点付きのタイムラインへ', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const n = poll(attention(null, '2026-12-10T00:01:00Z', [], [alarm('a1', '2026-12-10T00:01:00Z')]))!
    expect(n.body).toBe('esx-02')
    expect(new URLSearchParams(n.hash.split('?')[1]).get('anchor')).toBe('2026-12-10T00:59:00.000Z')
  })

  it('複数は 1 枚にまとめ、件数と先頭の名前を出して通知履歴へ', () => {
    poll(attention(5, '2026-12-10T00:00:00Z'))
    const n = poll(attention(7, '2026-12-10T00:01:00Z', [fired(7), fired(6)], [alarm('a1', '2026-12-10T00:01:00Z')]))!
    expect(n.title).toBe('新しいアラートが 3 件あります')
    expect(n.body).toBe('rule-7（esx-01）、rule-6（esx-01）、Host connection lost（esx-02）')
    expect(n.hash).toBe('#/alerts')
    expect(n.tag).toBe('vea-new-alert-7-a1')
  })

  it('行を上限で切ったときは「以上」を付け、重大アラームだけなら概要へ', () => {
    poll(attention(null, '2026-12-10T00:00:00Z'))
    const items = [alarm('a2', '2026-12-10T00:02:00Z'), alarm('a1', '2026-12-10T00:01:00Z')]
    const n = poll(attention(null, '2026-12-10T00:02:00Z', [], items, { alarms: 30 }))!
    expect(n.title).toBe('新しいアラートが 2 件以上あります')
    expect(n.hash).toBe('#/summary')
  })
})

describe('デスクトップ通知の設定と表示', () => {
  const created: { title: string; options: NotificationOptions }[] = []
  class FakeNotification {
    static permission: NotificationPermission = 'granted'
    static requestPermission = vi.fn()
    onclick: (() => void) | null = null
    close = vi.fn()
    constructor(title: string, options: NotificationOptions) {
      created.push({ title, options })
    }
  }
  const sample = { title: 't', body: 'b', tag: 'tag-1', hash: '#/alerts' }

  beforeEach(() => {
    created.length = 0
    FakeNotification.permission = 'granted'
    vi.stubGlobal('Notification', FakeNotification)
    vi.stubGlobal('isSecureContext', true)
  })

  it('既定は無効で、無効なら許可があっても出さない', () => {
    expect(readDesktopNotificationEnabled()).toBe(false)
    expect(showDesktopNotification(sample, vi.fn())).toBe(false)
    expect(created).toHaveLength(0)
  })

  it('有効で許可があれば、tag 付きで出し、押すと行き先へ移る', () => {
    writeDesktopNotificationEnabled(true)
    const open = vi.fn()
    expect(showDesktopNotification(sample, open)).toBe(true)
    expect(created).toEqual([{ title: 't', options: { body: 'b', tag: 'tag-1' } }])
  })

  it('有効の設定は利用者ごとで、別の利用者には引き継がない', () => {
    writeDesktopNotificationEnabled(true)
    resetNewAlertCountForTests({ user: 'user:u2', session: 'session:u2:s1' })
    expect(readDesktopNotificationEnabled()).toBe(false)
    expect(showDesktopNotification(sample, vi.fn())).toBe(false)
    resetNewAlertCountForTests(null)
    expect(readDesktopNotificationEnabled()).toBe(false)
  })

  it.each(['default', 'denied'] as const)('許可が %s なら出さない（取り消された場合を含む）', (permission) => {
    writeDesktopNotificationEnabled(true)
    FakeNotification.permission = permission
    expect(desktopNotificationState()).toBe(permission)
    expect(showDesktopNotification(sample, vi.fn())).toBe(false)
    expect(created).toHaveLength(0)
  })

  it('安全でないページ（localhost 以外の HTTP）では insecure で、出さない', () => {
    writeDesktopNotificationEnabled(true)
    vi.stubGlobal('isSecureContext', false)
    expect(desktopNotificationState()).toBe('insecure')
    expect(showDesktopNotification(sample, vi.fn())).toBe(false)
  })

  it('Notification が無いブラウザでは例外を出さずに unsupported', () => {
    vi.stubGlobal('Notification', undefined)
    writeDesktopNotificationEnabled(true)
    expect(desktopNotificationState()).toBe('unsupported')
    expect(showDesktopNotification(sample, vi.fn())).toBe(false)
  })

  it('通知の作成が例外でも、呼び出し元へ例外を出さない', () => {
    writeDesktopNotificationEnabled(true)
    vi.stubGlobal('Notification', Object.assign(function Broken() { throw new TypeError('Illegal constructor') }, { permission: 'granted' }))
    expect(showDesktopNotification(sample, vi.fn())).toBe(false)
  })
})
