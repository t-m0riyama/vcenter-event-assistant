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
  readCursor,
  readOwned,
  writeCursor,
  writeOwned,
  type CountResult,
} from './newAlertCount'

export const NEW_ALERT_NOTIFIED_KEY = 'vea.new_alerts.notified'
export const DESKTOP_NOTIFICATION_ENABLED_KEY = 'vea.desktop_notifications_enabled'

/** まとめた通知の本文に名前を並べる数 */
const BODY_NAMES_LIMIT = 3

type FiredRow = NonNullable<DashboardAttention['new_fired']>['items'][number]
type AlarmRow = NonNullable<DashboardAttention['new_red_alarms']>['items'][number]

/** デスクトップ通知に出す内容。`tag` が同じ通知はブラウザが置き換えるので、複数のタブで同時に出しても多くは 1 枚になる。 */
export type NewAlertNotification = { title: string; body: string; tag: string; hash: string }

function firedTarget(row: FiredRow): string {
  return row.scope_name || row.entity_name || row.context_key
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

function buildNotification(fired: FiredRow[], alarms: AlarmRow[], truncated: boolean): NewAlertNotification {
  const tag = `vea-new-alert-${fired[0]?.id ?? 0}-${alarms[0]?.id ?? ''}`
  if (fired.length === 1 && alarms.length === 0 && !truncated) {
    const row = fired[0]
    return { title: `アラートが発火しました: ${firedName(row)}`, body: firedTarget(row), tag, hash: firedHash(row) ?? buildAppHash('alerts') }
  }
  if (alarms.length === 1 && fired.length === 0 && !truncated) {
    const row = alarms[0]
    return { title: `重大アラーム: ${row.alarm_name}`, body: row.entity_name, tag, hash: alarmHash(row) ?? buildAppHash('summary') }
  }
  const names = [
    ...fired.map((row) => `${firedName(row)}（${firedTarget(row)}）`),
    ...alarms.map((row) => `${row.alarm_name}（${row.entity_name}）`),
  ]
  const more = names.length > BODY_NAMES_LIMIT ? ' ほか' : ''
  return {
    title: `新しいアラートが ${names.length} 件${truncated ? '以上' : ''}あります`,
    body: names.slice(0, BODY_NAMES_LIMIT).join('、') + more,
    tag,
    // 発火したアラートがあれば通知履歴、重大アラームだけなら概要（「対処が必要なもの」に出る）
    hash: buildAppHash(fired.length > 0 ? 'alerts' : 'summary'),
  }
}

/**
 * attention の応答（件数に取り込んだ後の結果と組で）から、まだ知らせていない行を知らせる内容にし、知らせた
 * 記憶を進める。基準を取った最初の応答と、記憶を戻した応答では知らせない（戻したときは知らせた記憶も戻す）。
 */
export function noticeFromAttention(att: DashboardAttention, result: CountResult): NewAlertNotification | null {
  const scope = activeNewAlertScope()
  if (scope === null || result.baseline) return null
  const notified = readCursor('local', NEW_ALERT_NOTIFIED_KEY, scope.user)
  if (result.rolledBackTo !== null) {
    if (notified !== null && notified.historyId > result.rolledBackTo) {
      writeCursor('local', NEW_ALERT_NOTIFIED_KEY, scope.user, { ...notified, historyId: result.rolledBackTo })
    }
    return null
  }
  const newFired = att.new_fired
  const newAlarms = att.new_red_alarms
  if (!newFired && !newAlarms) return null

  const from = laterCursor(countFrom(scope), notified)
  const firedItems = newFired?.items ?? []
  const alarmItems = newAlarms?.items ?? []
  const fired = firedItems.filter((row) => isNewFired(from, row))
  const alarms = alarmItems.filter((row) => !coversAlarm(from, row))
  if (fired.length === 0 && alarms.length === 0) return null

  // 区間は行（先頭 20 件）より多く返る marks で記憶する（行に出なかった分も、まとめた件数で知らせたことにする）
  const marks = alarmMarksOf(att).filter((m) => !coversAlarm(from, { id: m.id, first_seen_at: m.at }))
  // 時刻はサーバーの精度のまま比べる（ミリ秒に丸めると、同じミリ秒の中の前の時刻を記憶しうる）
  const alarmsAt = marks.reduce<string | null>((acc, m) => laterAt(acc, m.at), null)
  const firedAt = fired.reduce<string | null>((acc, row) => laterAt(acc, row.occurred_at), null)
  const next = laterCursor(notified, {
    historyId: Math.max(0, ...fired.map((row) => row.id)),
    firedAt,
    alarmsAt,
    alarms: marks,
  })
  if (next !== null) writeCursor('local', NEW_ALERT_NOTIFIED_KEY, scope.user, next)
  // 応答の行は上限で切ってある。全部が未通知で、件数が行より多ければ、知らせる数は分からない
  const truncated = (fired.length === firedItems.length && (newFired?.total ?? 0) > firedItems.length)
    || (alarms.length === alarmItems.length && (newAlarms?.total ?? 0) > alarmItems.length)
  return buildNotification(fired, alarms, truncated)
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
