/**
 * 画面を開いている間の新しいアラートの件数（Issue #556）。ページのタイトルの先頭に出す。
 *
 * タブの印と同じ `GET /api/dashboard/attention`（全タブで 60 秒ごと）に基準を付けて問い合わせ、
 * 基準より後に発火したアラート（通知履歴の発火の行）と、新しく見えた重大アラーム（アプリの時計の
 * `first_seen_at` で見る）を受け取る。
 *
 * 発火の基準は、行の id と発火の時刻（`occurred_at` の最大。アプリの時計）の組。SQLite は消した最大の id を次の
 * 行に使い回し、DB を作り直すと id は 1 から始まる。時刻は戻らないので、どちらのときも id は基準以下で時刻が
 * 基準より後の行として数えられる。このタブの控え（`lastKnown`）の発火の部分は、最大を取らず、最新の応答の値に
 * 置き換える（行が消えると最新の id は下がる。古い控えで見ると、その後の行を見たことにしてしまうため）。
 *
 * 記憶は 2 つ。どちらも値に持ち主を入れ、ログインし直し・別の利用者では読まない（チャットの保存と同じ）。
 * - 基準（sessionStorage、ブラウザのタブごと・ログインのセッションごと）: このタブで最初に受けた応答の最新の
 *   id・時刻。開く前（ログアウトしていた間を含む）の行は数えない。読み直しても残る。
 * - 見た（localStorage、利用者ごとに全タブで共有）: 概要か通知履歴のパネルが読み込みを終えたときに、
 *   読み始めた時点で分かっていた最新。件数はこれより後を数える。
 *
 * 重大アラームの区間の `first_seen_at` は保存の直前の時刻なので、vCenter の保存が並ぶと、基準より前の時刻の
 * 区間が後から確定することがある。問い合わせは見た記憶の時刻から `ALARM_LOOKBACK_MS` 遡らせ（このタブの
 * 基準より前には遡らない）、遡った幅の中で見た区間は id で除く。区間の id は、行（20 件まで）とは別に API が
 * `marks` で 500 件まで返す。それを超えた分は、返った中で最も古い区間より前とみなす。
 */
import type { DashboardAttention, Me } from '../api/schemas'
import { parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'

export const NEW_ALERT_BASELINE_KEY = 'vea.new_alerts.baseline'
export const NEW_ALERT_SEEN_KEY = 'vea.new_alerts.seen'
/**
 * デスクトップ通知で知らせた記憶（`newAlertNotice.ts`）。進めるのは通知の側だが、DB の作り直しで id を戻すのは
 * ここ（`ingestAttention`）で、基準・見た記憶と一緒に行う。巻き戻しの応答は古い応答として捨てて問い合わせ直す
 * ので、通知の側に渡すと戻しそこなう。
 */
export const NEW_ALERT_NOTIFIED_KEY = 'vea.new_alerts.notified'
/** 同じタブで「見た」を記録したときに window に出すイベント（ほかのタブは storage イベントで知る） */
export const NEW_ALERTS_SEEN_EVENT = 'vea:new-alerts-seen'
/**
 * このタブで最初に件数を数えた応答を取り込んだときに window に出すイベント。読み直しの直後は、パネルの読み込みが
 * 最初の応答より先に終わり、見たことにできない。表示中のパネルは、これを受けて表示を残したまま読み直す。
 */
export const NEW_ALERTS_KNOWN_EVENT = 'vea:new-alerts-known'

/** 重大アラームの基準を遡らせる幅。区間の保存は vCenter から読んだ後の DB だけの短いトランザクションなので、十分に広い。 */
export const ALARM_LOOKBACK_MS = 5 * 60_000
/** 遡った幅の中で覚える区間の数の上限（API の `marks` の上限と同じ） */
const ALARM_MARKS_LIMIT = 500
const EPOCH = '1970-01-01T00:00:00Z'

type AlarmRow = NonNullable<DashboardAttention['new_red_alarms']>['items'][number]
type FiredRow = NonNullable<DashboardAttention['new_fired']>['items'][number]

/** 区間の id と、初めて見た時刻（サーバーの文字列のまま） */
export type AlarmMark = { readonly id: string; readonly at: string }

/**
 * 発火の行の id と発火の時刻、アラームの区間を初めて見た時刻。`alarms` は `alarmsAt` から遡った幅の中で既に数えた区間。
 * 時刻はサーバーの文字列のまま持つ（送るときにミリ秒より細かい桁を落とさない）。`firedAt` が null なら id だけで比べる。
 */
export type NoticeCursor = {
  readonly historyId: number
  readonly firedAt: string | null
  readonly alarmsAt: string | null
  readonly alarms: readonly AlarmMark[]
}

/** 記憶の持ち主。基準はログインのセッションごと、見た記憶は利用者ごと。 */
export type NewAlertScope = { readonly user: string; readonly session: string }

let activeScope: NewAlertScope | null = null
/** このタブが最後に受けた応答で分かっている最新（パネルが読み始めた時点の控えに使う） */
let lastKnown: NoticeCursor | null = null

/** ログインした利用者から持ち主を決める。認証が無効なサーバーでは 1 人として扱う。 */
export function newAlertScopeOf(me: Me): NewAlertScope | null {
  if (!me.auth_enabled) return { user: 'auth-disabled', session: 'auth-disabled' }
  const principal = me.principal_id
  if (!principal) return null
  // principal_id は「利用者の id:セッションの id」
  const user = principal.split(':')[0]
  return user ? { user: `user:${user}`, session: `session:${principal}` } : null
}

/** ログイン・ログアウト・利用者の切り替えで呼ぶ（AuthGate）。持ち主が無い間は数えない。 */
export function activateNewAlertScope(scope: NewAlertScope | null): void {
  if (scope?.user === activeScope?.user && scope?.session === activeScope?.session) return
  activeScope = scope
  lastKnown = null
}

export function activeNewAlertScope(): NewAlertScope | null {
  return activeScope
}

export type StorageKind = 'local' | 'session'

function storage(kind: StorageKind): Storage | null {
  try {
    const s = kind === 'local' ? globalThis.localStorage : globalThis.sessionStorage
    return s ?? null
  } catch {
    return null
  }
}

/**
 * 保存先に書けなかった値（ブラウザの方針で保存先が使えない・容量が足りない）。鍵ごとに、書けなかった最後の値と
 * 持ち主を持ち、そのタブの中だけで代わりに使う（読み直すと消える）。書けるように戻ったら消し、保存先を読む
 * （ほかのタブが書いた値を隠さない）。持ち主が違えば使わない（利用者が替わっても混ざらない）。
 */
const memoryFallback = new Map<string, { owner: string; value: unknown }>()

function memoryKey(kind: StorageKind, key: string): string {
  return `${kind}:${key}`
}

/** 持ち主が一致するときだけ値を返す。 */
export function readOwned(kind: StorageKind, key: string, owner: string): unknown {
  const memory = memoryFallback.get(memoryKey(kind, key))
  if (memory !== undefined && memory.owner === owner) return memory.value
  try {
    const raw = storage(kind)?.getItem(key)
    if (!raw) return null
    const v: unknown = JSON.parse(raw)
    if (typeof v !== 'object' || v === null) return null
    const record = v as Record<string, unknown>
    return record.owner === owner ? record.value ?? null : null
  } catch {
    return null
  }
}

export function writeOwned(kind: StorageKind, key: string, owner: string, value: unknown): void {
  const k = memoryKey(kind, key)
  try {
    const s = storage(kind)
    if (s === null) throw new Error('storage unavailable')
    s.setItem(key, JSON.stringify({ owner, value }))
    memoryFallback.delete(k)
  } catch {
    // 保存できないときは、このタブの中だけメモリで覚える（読み直すと消える）
    memoryFallback.set(k, { owner, value })
  }
}

function readableAt(v: unknown): v is string {
  return typeof v === 'string' && Number.isFinite(parseApiUtcInstantMs(v))
}

/**
 * 保存の値を読む。id は 0 以上の安全な整数、時刻は読めるものだけを受ける（壊れた値を送ると API が 422 を返し、
 * タブの印が止まるため）。`firedAt` の無い値（前の形）は null として読む。
 */
function parseCursor(v: unknown): NoticeCursor | null {
  if (typeof v !== 'object' || v === null) return null
  const { historyId, firedAt, alarmsAt, alarms } = v as Record<string, unknown>
  if (typeof historyId !== 'number' || !Number.isSafeInteger(historyId) || historyId < 0) return null
  if (firedAt !== undefined && firedAt !== null && !readableAt(firedAt)) return null
  if (alarmsAt !== null && !readableAt(alarmsAt)) return null
  const marks = Array.isArray(alarms)
    ? alarms.filter((m): m is AlarmMark => typeof m?.id === 'string' && readableAt(m?.at))
    : []
  return { historyId, firedAt: firedAt ?? null, alarmsAt, alarms: marks }
}

export function readCursor(kind: StorageKind, key: string, owner: string): NoticeCursor | null {
  return parseCursor(readOwned(kind, key, owner))
}

export function writeCursor(kind: StorageKind, key: string, owner: string, cursor: NoticeCursor): void {
  writeOwned(kind, key, owner, cursor)
}

/** ミリ秒の精度の時刻。遡る幅の計算だけに使い、2 つの時刻の前後は `compareAt` で比べる。 */
export function atMs(at: string | null): number {
  if (at === null) return -Infinity
  const ms = parseApiUtcInstantMs(at)
  return Number.isFinite(ms) ? ms : -Infinity
}

/** 秒より細かい桁を比べる桁数（API はマイクロ秒まで返す。余裕を持たせる） */
const FRACTION_DIGITS = 12

/** 秒までの時刻（ミリ秒）と、秒の小数部の桁（右を 0 で埋めた文字列）。読めなければ null。 */
function splitAt(at: string): { seconds: number; fraction: string } | null {
  const m = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:[.,](\d+))?(.*)$/.exec(at.trim())
  if (m === null) return null
  const seconds = parseApiUtcInstantMs(`${m[1]}${m[3]}`)
  if (!Number.isFinite(seconds)) return null
  return { seconds, fraction: (m[2] ?? '').slice(0, FRACTION_DIGITS).padEnd(FRACTION_DIGITS, '0') }
}

/**
 * 2 つの時刻の前後（負なら a が前、0 なら同じ、正なら a が後）。サーバーの文字列の精度を落とさずに比べる
 * （ミリ秒に丸めると、同じミリ秒の中の 2 つの発火の前後が分からず、読んだ行を数え続ける）。
 * タイムゾーンの表記（`Z`・`+00:00`・無し）と小数の桁数の違いを扱う。null と読めない時刻は最も前。
 */
export function compareAt(a: string | null, b: string | null): number {
  const x = a === null ? null : splitAt(a)
  const y = b === null ? null : splitAt(b)
  if (x === null || y === null) return x === null ? (y === null ? 0 : -1) : 1
  if (x.seconds !== y.seconds) return x.seconds < y.seconds ? -1 : 1
  return x.fraction < y.fraction ? -1 : x.fraction > y.fraction ? 1 : 0
}

export function laterAt(a: string | null, b: string | null): string | null {
  return compareAt(b, a) > 0 ? b : a
}

/** 項目ごとに新しい方を取る。遡った幅の中の区間は両方を合わせる。 */
export function laterCursor(a: NoticeCursor | null, b: NoticeCursor | null): NoticeCursor | null {
  if (a === null) return b
  if (b === null) return a
  const alarmsAt = laterAt(a.alarmsAt, b.alarmsAt)
  const floor = atMs(alarmsAt) - ALARM_LOOKBACK_MS
  const byId = new Map<string, AlarmMark>()
  for (const m of [...a.alarms, ...b.alarms]) if (atMs(m.at) > floor) byId.set(m.id, m)
  return {
    historyId: Math.max(a.historyId, b.historyId),
    firedAt: laterAt(a.firedAt, b.firedAt),
    alarmsAt,
    alarms: [...byId.values()].sort((x, y) => compareAt(y.at, x.at)).slice(0, ALARM_MARKS_LIMIT),
  }
}

/** 発火の行が記憶より後か（API の条件と同じ: id が大きいか、発火の時刻が後）。 */
export function isNewFired(cursor: NoticeCursor | null, row: Pick<FiredRow, 'id' | 'occurred_at'>): boolean {
  if (cursor === null) return true
  return row.id > cursor.historyId || (cursor.firedAt !== null && compareAt(row.occurred_at, cursor.firedAt) > 0)
}

export function sameCursor(a: NoticeCursor | null, b: NoticeCursor | null): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

/** 記憶がこの区間を既に含むか（時刻が記憶以前で、遡った幅の中なら id で数えたことがあるもの）。 */
export function coversAlarm(cursor: NoticeCursor | null, row: Pick<AlarmRow, 'id' | 'first_seen_at'>): boolean {
  if (cursor === null) return false
  if (compareAt(row.first_seen_at, cursor.alarmsAt) > 0) return false
  if (atMs(row.first_seen_at) <= atMs(cursor.alarmsAt) - ALARM_LOOKBACK_MS) return true
  return cursor.alarms.some((m) => m.id === row.id)
}

function latestOf(att: DashboardAttention): NoticeCursor {
  return {
    historyId: att.latest_fired_history_id ?? 0,
    firedAt: att.latest_fired_occurred_at ?? null,
    alarmsAt: att.latest_alarm_seen_at ?? null,
    alarms: [],
  }
}

/** 応答の区間の id と時刻。`marks`（500 件まで）があればそれを、古いサーバーなら行を使う。 */
export function alarmMarksOf(att: DashboardAttention): AlarmMark[] {
  const alarms = att.new_red_alarms
  if (!alarms) return []
  return alarms.marks
    ? alarms.marks.map((m) => ({ id: m.id, at: m.first_seen_at }))
    : alarms.items.map((row) => ({ id: row.id, at: row.first_seen_at }))
}

/** 応答で分かった最新。受け取った区間（遡った幅の中を含む）も、すべて分かっているものとして持つ。 */
function knownOf(att: DashboardAttention): NoticeCursor {
  const marks = alarmMarksOf(att)
  const latest = latestOf(att)
  const top = marks.reduce<string | null>((acc, m) => laterAt(acc, m.at), latest.alarmsAt)
  return laterCursor(
    { ...latest, alarmsAt: top, alarms: [] },
    { historyId: 0, firedAt: null, alarmsAt: top, alarms: marks },
  )!
}

function readBaseline(scope: NewAlertScope): NoticeCursor | null {
  return readCursor('session', NEW_ALERT_BASELINE_KEY, scope.session)
}

function readSeen(scope: NewAlertScope): NoticeCursor | null {
  return readCursor('local', NEW_ALERT_SEEN_KEY, scope.user)
}

/** 件数を数える起点。このタブの基準と、見た記憶の新しい方。基準が無ければ（最初の応答の前）null。 */
export function countFrom(scope: NewAlertScope | null = activeScope): NoticeCursor | null {
  if (scope === null) return null
  const baseline = readBaseline(scope)
  return baseline === null ? null : laterCursor(baseline, readSeen(scope))
}

/** attention の問い合わせに付ける基準（`?` から）。持ち主が無いか、このタブで最初の応答を受ける前は空文字。 */
export function attentionQuery(): string {
  const scope = activeScope
  if (scope === null) return ''
  const baseline = readBaseline(scope)
  const from = countFrom(scope)
  if (baseline === null || from === null) return ''
  // 遡るのは見た記憶の時刻から。このタブの基準より前には遡らない（開く前の区間を数えない）。
  // 基準そのものを送るときは、サーバーの文字列のまま送る（ミリ秒より細かい桁を落とすと、基準ちょうどの区間が入る）
  const back = atMs(from.alarmsAt) - ALARM_LOOKBACK_MS
  const floor = atMs(baseline.alarmsAt)
  let after: string
  if (back > floor) after = new Date(back).toISOString()
  else after = baseline.alarmsAt ?? EPOCH
  const params = new URLSearchParams({ fired_after_id: String(from.historyId) })
  if (from.firedAt !== null) params.set('fired_after_at', from.firedAt)
  params.set('red_alarms_after', after)
  return `?${params}`
}

export type CountResult = {
  /** タイトルに出す件数。`stale` なら null（前の件数のまま、問い合わせ直す） */
  readonly count: number | null
  /** 送った基準が今の記憶と違う（見た記憶が進んだ・巻き戻した）。応答の件数は使わず問い合わせ直す */
  readonly stale: boolean
  /** 発火の行の記憶を戻した先（DB の作り直しなど）。戻していなければ null */
  readonly rolledBackTo: number | null
  /** 最初の応答で基準を取った */
  readonly baseline: boolean
}

const NO_COUNT: CountResult = { count: 0, stale: false, rolledBackTo: null, baseline: false }

/** 送った基準の発火の行の id。基準を付けていなければ null。 */
function sentFiredAfter(sentQuery: string): number | null {
  if (!sentQuery.startsWith('?')) return null
  const raw = new URLSearchParams(sentQuery.slice(1)).get('fired_after_id')
  const n = raw === null ? NaN : Number(raw)
  return Number.isFinite(n) ? n : null
}

function clampHistoryId(kind: StorageKind, key: string, owner: string, to: number): void {
  const current = readCursor(kind, key, owner)
  if (current !== null && current.historyId > to) writeCursor(kind, key, owner, { ...current, historyId: to })
}

/**
 * attention の応答を取り込み、タイトルに出す件数を返す。`sentQuery` はその要求に付けた基準（`attentionQuery()` の値）。
 *
 * - このタブで最初の応答なら基準にし、0 件とする。
 * - サーバーが基準を解して答え（`new_fired` がある）、最新の発火の id が送った基準より小さいときだけ、記憶を
 *   その id まで戻す（DB の作り直し）。ほかのタブの古い応答や、項目の無い古いサーバーの応答では戻さない。
 * - 送った基準が今の記憶と違えば（見た記憶が進んだ後に届いた応答）、件数は使わない。
 */
export function ingestAttention(att: DashboardAttention, sentQuery: string): CountResult {
  const scope = activeScope
  if (scope === null) return NO_COUNT
  // 古いサーバー（項目が無い）の応答では基準を取らない（新しいサーバーに替わると過去の行を全部数えるため）
  if (att.latest_fired_history_id === undefined && readBaseline(scope) === null) return NO_COUNT
  const firstKnown = lastKnown === null
  const known = knownOf(att)
  // 発火の部分は最新の応答の値に置き換える（行が消えると下がる）。区間は遡った幅の中を合わせて持つ
  lastKnown = { ...laterCursor(lastKnown, known)!, historyId: known.historyId, firedAt: known.firedAt }
  if (readBaseline(scope) === null) {
    writeCursor('session', NEW_ALERT_BASELINE_KEY, scope.session, latestOf(att))
    return { ...NO_COUNT, baseline: true }
  }
  if (firstKnown) window.dispatchEvent(new Event(NEW_ALERTS_KNOWN_EVENT))
  const sent = sentFiredAfter(sentQuery)
  const latestFired = att.latest_fired_history_id
  if (att.new_fired && latestFired !== undefined && sent !== null && (latestFired ?? 0) < sent) {
    const to = latestFired ?? 0
    clampHistoryId('session', NEW_ALERT_BASELINE_KEY, scope.session, to)
    clampHistoryId('local', NEW_ALERT_SEEN_KEY, scope.user, to)
    // 知らせた記憶も戻す（戻さないと、使い回された小さい id の発火を件数では数えるのに知らせない）
    clampHistoryId('local', NEW_ALERT_NOTIFIED_KEY, scope.user, to)
    return { count: null, stale: true, rolledBackTo: to, baseline: false }
  }
  if (sentQuery !== attentionQuery()) return { count: null, stale: true, rolledBackTo: null, baseline: false }

  const from = countFrom(scope)
  const fired = att.new_fired?.total ?? 0
  return { ...NO_COUNT, count: fired + newAlarmCount(att, from) }
}

/**
 * 重大アラームの件数。遡った幅の中で既に数えた区間を id で除く。`marks` の上限を超えて返らなかった区間は、
 * 返った中で最も古い区間より前とみなし、それを既に数えていれば除く（後から確定した区間を取りこぼしうる）。
 */
function newAlarmCount(att: DashboardAttention, from: NoticeCursor | null): number {
  const alarms = att.new_red_alarms
  if (!alarms) return 0
  const marks = alarmMarksOf(att)
  const covered = marks.filter((m) => coversAlarm(from, { id: m.id, first_seen_at: m.at })).length
  const unreturned = Math.max(0, alarms.total - marks.length)
  const oldest = marks.at(-1)
  const unreturnedCovered = unreturned > 0 && oldest !== undefined && compareAt(oldest.at, from?.alarmsAt ?? null) <= 0
  return Math.max(0, alarms.total - covered - (unreturnedCovered ? unreturned : 0))
}

/** 見たことにする種類。通知履歴は発火したアラートだけ、概要は発火したアラートと重大アラーム。 */
export type NewAlertSource = 'fired' | 'alarms'

function markSeen(scope: NewAlertScope, part: NoticeCursor): void {
  const seen = readSeen(scope)
  const next = laterCursor(seen, part)
  if (next === null || sameCursor(seen, next)) return
  writeCursor('local', NEW_ALERT_SEEN_KEY, scope.user, next)
  window.dispatchEvent(new Event(NEW_ALERTS_SEEN_EVENT))
}

/**
 * パネルが読み込みを始めるときに呼び、読み込みを終えたら返した関数を呼ぶ。読み始めた時点で分かっていた
 * 最新を、パネルを表示していて（`shown`）ページが見えていれば、見たことにする。
 * 読み込みの後に届いた行は画面にまだ出ていないので、見たことにしない。
 */
export function beginNewAlertsView(source: NewAlertSource): (shown: boolean) => void {
  const scope = activeScope
  const snapshot = lastKnown
  return (shown) => {
    if (!shown || scope === null || snapshot === null || scope !== activeScope) return
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    markSeen(
      scope,
      source === 'fired'
        ? { historyId: snapshot.historyId, firedAt: snapshot.firedAt, alarmsAt: null, alarms: [] }
        : { historyId: 0, firedAt: null, alarmsAt: snapshot.alarmsAt, alarms: snapshot.alarms },
    )
  }
}

/** テスト用: タブの中の控えを捨てる（読み直しを再現する）。 */
export function resetNewAlertCountForTests(scope: NewAlertScope | null = null): void {
  activeScope = scope
  lastKnown = null
  memoryFallback.clear()
}
