import type { EntityStateChangesResponse, EntityStatesResponse } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { EntityKind } from '../../routing/entityHash'

/**
 * 対象の詳細画面の「現在の状態」の区画の読み方と書き方（計画書 6.7、Issue #553 の PR G）。
 *
 * どの種類で何を読むかは {@link ENTITY_STATE_READS} の 1 つの表だけで決める（ライセンスの割り当てを出すかは、
 * 計画書 9 章の 22 の推す案で実装した。変えるときは表の 1 か所を変える）。
 */

/** 現在の状態の区画を出す種類（クラスタとネットワークには状態のキーが無い。計画書 4.0）。 */
export type EntityStateKind = Extract<EntityKind, 'host' | 'vm' | 'datastore'>

export type EntityStateReads = {
  /** ``key`` を付けて別に読む、要素を持つキー（1 キーに数百の要素があるので、``key`` を省いた応答には入らない）。 */
  readonly elementKeys: readonly ('host.sensor' | 'host.hardware_status')[]
  /**
   * そのホストに割り当てたライセンスを読むか（計画書 9 章の 22。未決で、推す案の「ホストだけ出す」で実装した）。
   * 偽にすると、要求を送らず、{@link LICENSE_ELSEWHERE_NOTE} を出す。
   */
  readonly assignedLicense: boolean
}

/** 種類ごとの読み方の表（ここだけを変える）。ホストは 5 本（ライセンスを読まなければ 4 本）、VM とデータストアは 2 本。 */
export const ENTITY_STATE_READS: Readonly<Record<EntityStateKind, EntityStateReads>> = {
  host: { elementKeys: ['host.sensor', 'host.hardware_status'], assignedLicense: true },
  vm: { elementKeys: [], assignedLicense: false },
  datastore: { elementKeys: [], assignedLicense: false },
}

/**
 * ライセンスを読まない設定のときの注記（計画書 6.7）。計画書は (a) の文言を「概要の『対処が必要なもの』で確かめられます」と
 * していたが、今の概要の「対処が必要なもの」は期限（``attention/expirations``）を読んでいないので、無い場所へ案内しない。
 */
export const LICENSE_ELSEWHERE_NOTE = 'ホストに割り当てたライセンスは、この画面には出していません。'

/** 要素の表示名（区画の小見出し）。 */
export const ELEMENT_KEY_TITLES: Readonly<Record<EntityStateReads['elementKeys'][number], string>> = {
  'host.sensor': 'センサー',
  'host.hardware_status': 'ハードウェアの状態',
}

type Recording = Pick<EntityStatesResponse, 'status' | 'last_success_at' | 'last_failure_at'>

/**
 * 収集の記録の説明。``disabled``・``not_recorded``・最後の収集の失敗（値が古い）を分ける。ok で失敗していなければ null。
 * 持ち越しは行ごとに {@link carriedOverNote} で書く（収集は成功しても、読めなかったキーだけ前の値のことがある）。
 */
export function recordingNotice({ status, last_success_at: success, last_failure_at: failure }: Recording, timeZone: string): string | null {
  const time = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  if (status === 'disabled') {
    return success
      ? `この環境では、状態を収集していません。値は最後に収集した ${time(success)} のものです。`
      : 'この環境では、状態を収集していません。'
  }
  if (status === 'not_recorded') return 'まだ状態を収集していません。'
  if (failure && (!success || parseApiUtcInstantMs(failure) > parseApiUtcInstantMs(success))) {
    return success
      ? `最後の状態の収集（${time(failure)}）は失敗しました。値は最後に成功した収集（${time(success)}）のものです。`
      : `最後の状態の収集（${time(failure)}）は失敗しました。`
  }
  return null
}

export function carriedOverNote(verifiedAt: string, timeZone: string): string {
  return `前回の値（今回は読めませんでした。最後に確かめた時刻: ${formatIsoInTimeZone(verifiedAt, timeZone)}）`
}

/** 健全性の色の名前（vSphere の ``ManagedEntityStatus`` とセンサーの ``healthState`` の key）。 */
const HEALTH: Record<string, { label: string; badge: string }> = {
  green: { label: '正常', badge: 'badge badge--success' },
  yellow: { label: '警告', badge: 'badge badge--warning' },
  red: { label: '異常', badge: 'badge badge--error' },
  gray: { label: '不明', badge: 'badge badge--info' },
  unknown: { label: '不明', badge: 'badge badge--info' },
}

export function healthOf(status: unknown): { label: string; badge: string } {
  return (typeof status === 'string' && HEALTH[status.toLowerCase()]) || { label: status == null ? '不明' : String(status), badge: 'badge badge--info' }
}

const POWER: Record<string, string> = { poweredOn: '電源オン', poweredOff: '電源オフ', suspended: 'サスペンド' }
const TOOLS_RUNNING: Record<string, string> = {
  guestToolsRunning: '実行中',
  guestToolsNotRunning: '停止',
  guestToolsExecutingScripts: 'スクリプトの実行中',
}
const CONNECTION: Record<string, string> = { connected: '接続中', disconnected: '切断', notResponding: '応答なし' }
const REASONS: Record<string, string> = {
  powered_off: '電源オフのため確かめていません',
  not_reported: 'vCenter から報告がありません',
}

type Obj = Record<string, unknown>
const isObj = (value: unknown): value is Obj => typeof value === 'object' && value !== null && !Array.isArray(value)
const DAY_MS = 86_400_000

/** 期限までの日数（切れていれば負）。読めなければ null。 */
function daysLeft(iso: unknown, nowMs: number): number | null {
  if (typeof iso !== 'string') return null
  const at = parseApiUtcInstantMs(iso)
  if (Number.isNaN(at)) return null
  // 満の日数（切れてから 8 日と 6 時間なら -8。切れた瞬間は -0 にせず、切れていれば -1 以下にする）
  const days = (at - nowMs) / DAY_MS
  return days >= 0 ? Math.floor(days) : -Math.max(1, Math.floor(-days))
}

function expiryText(iso: unknown, timeZone: string, nowMs: number): string {
  if (typeof iso !== 'string') return '期限を読めません'
  const left = daysLeft(iso, nowMs)
  const rest = left === null ? '' : left < 0 ? `（${-left} 日前に切れました）` : `（あと ${left} 日）`
  return `期限 ${formatIsoInTimeZone(iso, timeZone)}${rest}`
}

const seconds = (value: unknown) => (typeof value === 'number' ? `${Math.abs(value)} 秒` : '不明')

/** キーごとの値の書き方。部品の無いキーは ``null`` を返し、呼ぶ側が JSON の文字列にする。 */
function describe(key: string, v: Obj, timeZone: string, nowMs: number): string | null {
  const time = (iso: unknown) => (typeof iso === 'string' ? formatIsoInTimeZone(iso, timeZone) : '不明')
  switch (key) {
    case 'vm.power':
      return POWER[String(v.power_state)] ?? String(v.power_state)
    case 'vm.tools': {
      if (typeof v.reason === 'string' && v.running == null) return REASONS[v.reason] ?? v.reason
      const running = TOOLS_RUNNING[String(v.running)] ?? String(v.running)
      return v.version ? `${running}（版 ${String(v.version)}）` : running
    }
    case 'vm.heartbeat':
      if (typeof v.reason === 'string' && v.status == null) return REASONS[v.reason] ?? v.reason
      return healthOf(v.status).label
    case 'vm.snapshots':
      if (v.count === 0) return 'なし'
      return v.oldest_created_at ? `${String(v.count)} 個（最も古いもの: ${time(v.oldest_created_at)}）` : `${String(v.count)} 個`
    case 'host.boot':
      return time(v.boot_time)
    case 'host.maintenance':
      return v.in_maintenance ? 'メンテナンスモード' : 'メンテナンスモードではない'
    case 'host.connection':
      return CONNECTION[String(v.connection_state)] ?? String(v.connection_state)
    case 'host.overall_status':
    case 'datastore.overall_status':
      return healthOf(v.status).label
    case 'host.sensors': {
      if (!v.runtime) return '健全性の情報を取得できませんでした'
      const count = (value: unknown) => (typeof value === 'number' ? `${value}` : '不明')
      const dropped = typeof v.dropped === 'number' && v.dropped > 0 ? `・上限で記録しなかった要素 ${v.dropped}` : ''
      return `数値のセンサー ${count(v.numeric_sensors)}・ハードウェアの要素 ${count(v.hardware_elements)}${dropped}`
    }
    case 'host.time': {
      if (typeof v.skew_seconds !== 'number') return '不明'
      const direction = v.skew_seconds === 0 ? '差なし' : `vCenter より ${seconds(v.skew_seconds)}${v.skew_seconds > 0 ? '進み' : '遅れ'}`
      const threshold = v.exceeds ? `（しきい値 ${seconds(v.threshold_seconds)}を超えています）` : ''
      return `${direction}${threshold}`
    }
    case 'host.ntp': {
      // サーバーの名前は出さない（件数だけ。計画書 6.7 の注意）
      const parts = [
        v.protocol === 'ptp' ? '時刻の同期: PTP' : null,
        `NTP サーバー ${typeof v.server_count === 'number' ? `${v.server_count} 件` : '不明'}`,
        v.running == null ? 'ntpd 不明' : v.running ? 'ntpd 実行中' : 'ntpd 停止',
        v.policy ? `起動の方針 ${String(v.policy)}` : null,
        v.ptp_running ? 'ptpd 実行中' : null,
      ]
      return parts.filter(Boolean).join('・')
    }
    case 'host.certificate':
      return v.not_after ? expiryText(v.not_after, timeZone, nowMs) : `期限を読めません（vCenter の判定: ${String(v.status ?? '不明')}）`
    case 'vcenter.license': {
      const name = v.license_name ? String(v.license_name) : '名前なし'
      const expiry = v.expiration === 'none' ? '期限なし' : v.expiration === 'unreadable' ? '期限を読めません' : expiryText(v.expires_at, timeZone, nowMs)
      return `${name}${v.evaluation ? '（評価版）' : ''}・${expiry}`
    }
    default:
      return null
  }
}

/** 値の書き方。切り詰めた値（文字列）と部品の無いキーは、そのまま・JSON の文字列で出す。 */
export function formatStateValue(key: string, value: unknown, timeZone: string, nowMs: number): string {
  if (isObj(value)) {
    const text = describe(key, value, timeZone, nowMs)
    if (text !== null) return text
  }
  if (value === null || value === undefined) return '—'
  return typeof value === 'string' ? value : JSON.stringify(value)
}

/** 重大度の印（色だけに頼らず、文字の印を添える）。印の要らない値は null。 */
export function stateBadge(key: string, value: unknown, nowMs: number): { label: string; badge: string } | null {
  if (!isObj(value)) return null
  switch (key) {
    case 'host.overall_status':
    case 'datastore.overall_status':
    case 'vm.heartbeat':
      return value.status == null ? null : healthOf(value.status)
    case 'host.connection':
      return value.connection_state === 'connected' ? null : { label: '要確認', badge: 'badge badge--warning' }
    case 'host.time':
      return value.exceeds ? { label: 'しきい値超え', badge: 'badge badge--warning' } : null
    case 'host.certificate':
    case 'vcenter.license': {
      const left = daysLeft(key === 'host.certificate' ? value.not_after : value.expires_at, nowMs)
      return left !== null && left < 0 ? { label: '期限切れ', badge: 'badge badge--error' } : null
    }
    default:
      return null
  }
}

type Change = EntityStateChangesResponse['items'][number]

/** 要素の見分け（センサー・ハードウェアは値の名前、無ければ要素の ID）。 */
function elementName(change: Change): string {
  if (!change.element) return ''
  const value = isObj(change.new_value) ? change.new_value : isObj(change.old_value) ? change.old_value : null
  return `（${value && typeof value.name === 'string' ? value.name : change.element}）`
}

/** 変化の 1 行の文。再起動の時刻はホストの時計の時刻なので、そう書く。 */
export function formatChange(change: Change, timeZone: string, nowMs: number): string {
  const label = `${change.key_label}${elementName(change)}`
  const value = (v: unknown) => (change.truncated ? `${String(v)}（切り詰め）` : formatStateValue(change.key, v, timeZone, nowMs))
  switch (change.kind) {
    case 'reboot':
      return change.occurred_at
        ? `ホストの再起動（ホストの時計で ${formatIsoInTimeZone(change.occurred_at, timeZone)}）`
        : 'ホストの再起動'
    case 'removed':
      return `${label}: 値が無くなりました（前の値: ${value(change.old_value)}）`
    case 'summary':
      return `${label}: 多くの要素が無くなりました（${value(change.old_value)}）`
    default:
      return `${label}: ${change.old_value == null ? '—' : value(change.old_value)} → ${change.new_value == null ? '—' : value(change.new_value)}`
  }
}

/** センサー・ハードウェアの要素の健全性（センサーは ``health``、ハードウェアは ``status``）。 */
export function elementHealth(key: string, value: unknown): string | null {
  if (!isObj(value)) return null
  const raw = key === 'host.sensor' ? value.health : value.status
  return typeof raw === 'string' ? raw.toLowerCase() : null
}
