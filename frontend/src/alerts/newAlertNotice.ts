/**
 * 画面を開いている間の新しいアラートのデスクトップ通知（Issue #556）。件数（`newAlertCount.ts`）と同じ応答から、
 * まだ知らせていない行を 1 枚の通知にまとめる。
 *
 * 知らせた記憶（localStorage、利用者ごとに全タブで共有）: デスクトップ通知に使った発火の最大の id と時刻
 * （件数と同じく、id か時刻のどちらかが後なら新しい）と、重大アラームの最後の時刻と遡った幅の中で知らせた区間。読み直し・ほかのタブで繰り返さない。設定が無効でも進める（後で有効にしても古い行を出さない）。
 * 設定（有効／無効）も利用者ごとに保存する（既定は無効）。
 */
import type { DashboardAttention } from '../api/schemas'
import { buildAppHash } from '../routing/appHashRouting'
import { timelineEntryHash } from '../routing/timelineHash'
import {
  activeNewAlertScope,
  alarmMarksOf,
  countFrom,
  coversAlarm,
  isNewFired,
  laterAt,
  laterCursor,
  NEW_ALERT_NOTIFIED_KEY,
  readCursor,
  readOwned,
  writeCursor,
  writeOwned,
  type AlarmMark,
  type CountResult,
} from './newAlertCount'
import { alertConditionText } from './stateConditions'

export { NEW_ALERT_NOTIFIED_KEY }
export const DESKTOP_NOTIFICATION_ENABLED_KEY = 'vea.desktop_notifications_enabled'

/** まとめた通知の本文に名前を並べる数 */
const BODY_NAMES_LIMIT = 3

type FiredRow = NonNullable<DashboardAttention['new_fired']>['items'][number]
type AlarmRow = NonNullable<DashboardAttention['new_red_alarms']>['items'][number]

/** デスクトップ通知に出す内容。`tag` が同じ通知はブラウザが置き換えるので、複数のタブで同時に出しても多くは 1 枚になる。 */
export type NewAlertNotification = { title: string; body: string; tag: string; hash: string }

function firedTarget(row: FiredRow): string {
  // 対象を列に持つ行（Issue #576）の鍵は UUID を含むので、名前が無ければ条件を出す
  return row.scope_name || row.target_label || row.entity_name || alertConditionText(row) || row.context_key
}

function firedName(row: FiredRow): string {
  return row.rule_name || `ルール #${row.rule_id}`
}

function firedHash(row: FiredRow): string | null {
  // 通知履歴の「タイムライン」のリンクと同じ形（障害パターンは対象で絞らない）
  const pattern = row.rule_type === 'event_pattern'
  return timelineEntryHash({
    at: row.occurred_at,
    vcenterId: row.vcenter_id,
    entity: pattern ? undefined : row.entity_name,
    entityMoid: row.vcenter_id && !pattern ? row.entity_moid : undefined,
  })
}

function alarmHash(row: AlarmRow): string | null {
  // 概要の「重大アラーム」の行のリンクと同じ形
  return timelineEntryHash({ at: row.triggered_at, vcenterId: row.vcenter_id, entity: row.entity_name, entityMoid: row.entity_moid })
}

/**
 * 行に出ない新しい分。行は上限（20 件）で切ってあり、知らせた行が上を占めると、後から確定した前の時刻の行は出ない。
 * `firedId` はその発火の行の id（数は分からない。最大の id で分かる 1 件だけ）、`alarms` は marks で分かる区間。
 */
type Unlisted = { firedId: number | null; alarms: AlarmMark[] }

function buildNotification(fired: FiredRow[], alarms: AlarmRow[], unlisted: Unlisted, truncated: boolean): NewAlertNotification {
  const hidden = unlisted.alarms.length + (unlisted.firedId === null ? 0 : 1)
  const tag = `vea-new-alert-${fired[0]?.id ?? unlisted.firedId ?? 0}-${alarms[0]?.id ?? unlisted.alarms[0]?.id ?? ''}`
  const exact = !truncated && hidden === 0
  if (fired.length === 1 && alarms.length === 0 && exact) {
    const row = fired[0]
    return { title: `アラートが発火しました: ${firedName(row)}`, body: firedTarget(row), tag, hash: firedHash(row) ?? buildAppHash('alerts') }
  }
  if (alarms.length === 1 && fired.length === 0 && exact) {
    const row = alarms[0]
    return { title: `重大アラーム: ${row.alarm_name}`, body: row.entity_name, tag, hash: alarmHash(row) ?? buildAppHash('summary') }
  }
  const names = [
    ...fired.map((row) => `${firedName(row)}（${firedTarget(row)}）`),
    ...alarms.map((row) => `${row.alarm_name}（${row.entity_name}）`),
  ]
  // 発火したアラートがあれば通知履歴、重大アラームだけなら概要（「対処が必要なもの」に出る）
  const toAlerts = fired.length > 0 || unlisted.firedId !== null
  const more = names.length > BODY_NAMES_LIMIT || (names.length > 0 && hidden > 0) ? ' ほか' : ''
  // 行に出ない分だけなら名前が無い。開く先を本文で示す
  const body = names.length > 0
    ? names.slice(0, BODY_NAMES_LIMIT).join('、') + more
    : toAlerts ? '通知履歴で確認できます' : '概要の「対処が必要なもの」で確認できます'
  return {
    title: `新しいアラートが ${names.length + hidden} 件${truncated || unlisted.firedId !== null ? '以上' : ''}あります`,
    body,
    tag,
    hash: buildAppHash(toAlerts ? 'alerts' : 'summary'),
  }
}

/**
 * attention の応答（件数に取り込んだ後の結果と組で）から、まだ知らせていない行を知らせる内容にし、知らせた
 * 記憶を進める。基準を取った最初の応答と、古い応答（記憶を戻した応答を含む）では知らせない（知らせた記憶は `ingestAttention` が基準と一緒に戻す）。
 */
export function noticeFromAttention(att: DashboardAttention, result: CountResult): NewAlertNotification | null {
  const scope = activeNewAlertScope()
  if (scope === null || result.baseline) return null
  // 巻き戻した応答は古い応答として捨てる。知らせた記憶は ingestAttention が戻してある
  if (result.stale || result.rolledBackTo !== null) return null
  const notified = readCursor('local', NEW_ALERT_NOTIFIED_KEY, scope.user)
  const newFired = att.new_fired
  const newAlarms = att.new_red_alarms
  if (!newFired && !newAlarms) return null

  const from = laterCursor(countFrom(scope), notified)
  const firedItems = newFired?.items ?? []
  const alarmItems = newAlarms?.items ?? []
  const fired = firedItems.filter((row) => isNewFired(from, row))
  const alarms = alarmItems.filter((row) => !coversAlarm(from, row))
  // 区間は行（先頭 20 件）より多く返る marks で見る。知らせた区間が行を占めると、遡る窓の中で後から確定した
  // 前の時刻の区間は marks にだけ出る。行が無いことで「知らせることが無い」と決めない
  const allMarks = alarmMarksOf(att)
  const marks = allMarks.filter((m) => !coversAlarm(from, { id: m.id, first_seen_at: m.at }))
  const listedAlarmIds = new Set(alarmItems.map((row) => row.id))
  // 発火の行は配信の順に作るので、id と時刻の順が入れ替わる。知らせた行が上を占めると、id が記憶より大きくても
  // 時刻が前の行は行に出ない。最大の id（応答の基準）が記憶より大きく、行に無ければ、その行を知らせていない
  const latestId = att.latest_fired_history_id ?? null
  const unlisted: Unlisted = {
    firedId: newFired && newFired.total > firedItems.length && latestId !== null && latestId > (from?.historyId ?? 0)
      && !firedItems.some((row) => row.id === latestId)
      ? latestId : null,
    alarms: newAlarms ? marks.filter((m) => !listedAlarmIds.has(m.id)) : [],
  }
  if (fired.length === 0 && alarms.length === 0 && unlisted.firedId === null && unlisted.alarms.length === 0) return null

  // 時刻はサーバーの精度のまま比べる（ミリ秒に丸めると、同じミリ秒の中の前の時刻を記憶しうる）
  const alarmsAt = marks.reduce<string | null>((acc, m) => laterAt(acc, m.at), null)
  const firedAt = fired.reduce<string | null>((acc, row) => laterAt(acc, row.occurred_at), null)
  const next = laterCursor(notified, {
    // 行に出ない発火は、その id までを知らせたことにする（時刻は行の分だけ。行に出ない行の時刻は行より前）
    historyId: Math.max(0, unlisted.firedId ?? 0, ...fired.map((row) => row.id)),
    firedAt,
    alarmsAt,
    alarms: marks,
  })
  if (next !== null) writeCursor('local', NEW_ALERT_NOTIFIED_KEY, scope.user, next)
  // 応答の行は上限で切ってある。発火は、全部が未通知で件数が行より多ければ、知らせる数は分からない。
  // 区間は marks で数が分かる。marks も上限（500 件）で切れて、返った分が全部未通知のときだけ分からない
  const truncated = (fired.length === firedItems.length && (newFired?.total ?? 0) > firedItems.length)
    || (marks.length === allMarks.length && (newAlarms?.total ?? 0) > allMarks.length)
  return buildNotification(fired, alarms, unlisted, truncated)
}

/** デスクトップ通知の設定（既定は無効）。ログインした利用者ごと。 */
export function readDesktopNotificationEnabled(): boolean {
  const scope = activeNewAlertScope()
  return scope !== null && readOwned('local', DESKTOP_NOTIFICATION_ENABLED_KEY, scope.user) === true
}

export function writeDesktopNotificationEnabled(enabled: boolean): void {
  const scope = activeNewAlertScope()
  if (scope !== null) writeOwned('local', DESKTOP_NOTIFICATION_ENABLED_KEY, scope.user, enabled)
}

/** `insecure` は安全でないページ（localhost 以外の HTTP）。ブラウザは通知を必ず拒む。 */
export type DesktopNotificationState = 'unsupported' | 'insecure' | NotificationPermission

function notificationApi(): typeof Notification | null {
  const api = (globalThis as { Notification?: typeof Notification }).Notification
  return typeof api === 'function' ? api : null
}

/** ブラウザの通知の許可の状態。毎回読み直す（ブラウザの設定で取り消されることがある）。 */
export function desktopNotificationState(): DesktopNotificationState {
  if ((globalThis as { isSecureContext?: boolean }).isSecureContext === false) return 'insecure'
  const api = notificationApi()
  if (api === null) return 'unsupported'
  try {
    return api.permission
  } catch {
    return 'unsupported'
  }
}

/** 許可を求める。設定で有効にした操作の中だけで呼ぶ。 */
export async function requestDesktopNotificationPermission(): Promise<DesktopNotificationState> {
  const state = desktopNotificationState()
  const api = notificationApi()
  if (state === 'insecure' || state === 'unsupported' || api === null) return state
  try {
    return await api.requestPermission()
  } catch {
    return desktopNotificationState()
  }
}

/** 設定が有効で、ブラウザが許可しているときだけ出す。出したら true。 */
export function showDesktopNotification(n: NewAlertNotification, onOpen: (hash: string) => void): boolean {
  if (!readDesktopNotificationEnabled() || desktopNotificationState() !== 'granted') return false
  const api = notificationApi()
  if (api === null) return false
  try {
    const notification = new api(n.title, { body: n.body, tag: n.tag })
    notification.onclick = () => {
      window.focus()
      onOpen(n.hash)
      notification.close()
    }
    return true
  } catch {
    // Android の Chrome などはページから作れない（Service Worker が要る）。タイトルの件数だけで知らせる
    return false
  }
}
