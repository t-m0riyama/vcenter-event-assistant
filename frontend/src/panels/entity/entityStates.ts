import type { EntityStateChangesResponse, EntityStatesResponse } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { EntityKind } from '../../routing/entityHash'
import { getCollectionFailureState } from '../../utils/collectionFailureState'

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
   * そのホストに割り当てたライセンスを読むか（計画書 9 章の 22）。推す案 (b)〔ホストに割り当てたライセンスの名前と
   * 期限を出す〕で実装。2026-12-10 に利用者が「出す」と決定。出さない設定にする場合は ``ENTITY_STATE_READS.host.assignedLicense`` を false。
   * 偽にすると、要求を送らず、{@link LICENSE_ELSEWHERE_NOTE} を出す。
   *
   * 制限: 収集は 1 つのホストに 2 つ目の割り当てがあると、その要素を ``<moid>#2`` と名付ける。この区画は要素を
   * ホストの moid と等しいもので絞るので、2 つ目以降の割り当ては出ない（計画書 6.7）。
   */
  readonly assignedLicense: boolean
  /** 物理 NIC のリンク（``host.pnic``。Issue #567）の今の値と変化を読むか。成否の記録がほかのキーと別なので、欄も分ける。 */
  readonly pnic: boolean
}

/**
 * 種類ごとの読み方の表（ここだけを変える）。ホストは 7 本（ライセンスを読まなければ 6 本）、VM とデータストアは 2 本。
 * 表に無い種類（クラスタ・ネットワークなど）は、何も読まない。
 */
export const ENTITY_STATE_READS: Readonly<Record<EntityStateKind, EntityStateReads>> = {
  host: { elementKeys: ['host.sensor', 'host.hardware_status'], assignedLicense: true, pnic: true },
  vm: { elementKeys: [], assignedLicense: false, pnic: false },
  datastore: { elementKeys: [], assignedLicense: false, pnic: false },
}

/**
 * ライセンスを読まない設定のときの注記（計画書 6.7）。計画書は (a) の文言を「概要の『対処が必要なもの』で確かめられます」と
 * していたが、今の概要の「対処が必要なもの」は期限（``attention/expirations``）を読んでいないので、無い場所へ案内しない。
 */
export const LICENSE_ELSEWHERE_NOTE = 'ホストに割り当てたライセンスは、この画面には出していません。'

/** 今の一覧から消えた対象（見出しの ``removed_at``）は状態を読まない。関係の区画と同じ扱い。 */
export const REMOVED_STATES_NOTE = '現在の状態はありません（この対象は今の一覧にありません）。'

/** 切り詰めた値・この画面で書き方を決めていない値の代わりの文（生の文字列には名前やアドレスが入りうる）。 */
export const OMITTED_VALUE = '（値が大きいため省略）'
export const UNDESCRIBED_VALUE = '（この画面では値を出していません）'

/** 収集を止めた環境で、保存した変化を出すときの注記。 */
export const DISABLED_CHANGES_NOTE = '状態の収集を止めているので、止めた後の変化は記録していません。'
export const NOT_RECORDED_CHANGES_NOTE = 'まだ状態を収集していないので、変化の記録はありません。'
/** 値の読み方の注記（Issue #567）。実機で確かめたら外す（計画書の PR F）。 */
export const PNIC_UNVERIFIED_NOTE = 'この値の読み方は、実機で確かめていません。vSphere Client の表示と見比べてください。'
/** 状態の記録は、前の値と比べて変化を作るので、初めて見つかった要素は変化にならない。 */
export const PNIC_CHANGES_SCOPE_NOTE = '新しく見つかった NIC は、変化に出ません。'
export const PNIC_NOT_RECORDED_CHANGES_NOTE = '物理 NIC のリンクをまだ読めていないので、変化は分かりません。'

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
  // 失敗が最後の成功より新しいか（ミリ秒より細かい差も見る）は、収集の失敗の表示と同じ判定にする
  if (failure && getCollectionFailureState(success, failure) === 'current') {
    return success
      ? `最後の状態の収集（${time(failure)}）は失敗しました。値は最後に成功した収集（${time(success)}）のものです。`
      : `最後の状態の収集（${time(failure)}）は失敗しました。`
  }
  return null
}

/**
 * 物理 NIC のリンクの記録の説明（Issue #567）。無効・まだ読めていない・最後の読み取りの失敗を、「リンクなし」と読めないように
 * 分けて書く。無効の理由は ``baseStatus``（ほかの状態の収集の記録）で分かれるので、それを読めていない間は書かない。
 */
export function pnicNotice(
  { status, last_success_at: success, last_failure_at: failure }: Recording, baseStatus: Recording['status'] | undefined, timeZone: string,
): string | null {
  const time = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  if (status === 'disabled') {
    const reason = baseStatus === undefined ? '' : baseStatus === 'disabled' ? '（状態の収集を止めているため）' : '（INVENTORY_STATE_PNIC_ENABLED）'
    return `物理 NIC のリンクの記録は無効です${reason}。`
  }
  if (status === 'not_recorded') {
    return `物理 NIC のリンクはまだ読めていません。${failure ? `最後の読み取り（${time(failure)}）は失敗しました。` : ''}`
  }
  if (!success || !failure || getCollectionFailureState(success, failure) !== 'current') return null
  return `最後の物理 NIC の読み取り（${time(failure)}）は失敗しました。値は最後に成功した読み取り（${time(success)}）のものです。`
}

/**
 * 物理 NIC の変化を、いつまで見ているかの注記。null のときだけ「変化はありません」と書ける。記録の状態は vCenter の
 * 単位なので、このホストを読めているかは今の値の行（``items``。取得できなければ null）で確かめる。
 */
export function pnicChangesGap(
  { last_success_at: success, last_failure_at: failure }: Omit<Recording, 'status'>, items: EntityStatesResponse['items'] | null, timeZone: string,
): string | null {
  if (items === null) return '物理 NIC の今の値を取得できないので、変化が無かったかは分かりません。'
  if (items.length === 0) return 'このホストの物理 NIC を読めていないので、変化は分かりません。'
  const oldest = oldestCarriedOver(items)
  if (oldest) return `このホストの物理 NIC を最後に確かめた時刻（${formatIsoInTimeZone(oldest.verified_at, timeZone)}）より後の変化は分かりません。`
  if (success && getCollectionFailureState(success, failure) === 'current') {
    return `最後に成功した読み取り（${formatIsoInTimeZone(success, timeZone)}）より後の変化は分かりません。`
  }
  return null
}

/** 時刻の書き方。既定は画面の書き方で、発火時の材料の区画は報告書の書き方（``formatReportTime``）を渡す。 */
export type TimeFormatter = (iso: string, timeZone: string) => string
const screenTime: TimeFormatter = (iso, timeZone) => formatIsoInTimeZone(iso, timeZone)

export function carriedOverNote(verifiedAt: string, timeZone: string, formatTime: TimeFormatter = screenTime): string {
  return `前回の値（今回は読めませんでした。最後に確かめた時刻: ${formatTime(verifiedAt, timeZone)}）`
}

type Carried = { carried_over: boolean; verified_at: string }

/** 持ち越した要素のうち、確かめた時刻がいちばん古いもの。 */
function oldestCarriedOver(items: readonly Carried[]): Carried | null {
  return items.filter((item) => item.carried_over)
    .reduce<Carried | null>((a, b) => (a && parseApiUtcInstantMs(a.verified_at) <= parseApiUtcInstantMs(b.verified_at) ? a : b), null)
}

/**
 * センサー・ハードウェアの状態の内訳に添える持ち越しの注記。要素ごとに確かめた時刻が違いうるので、件数と、いちばん古い
 * 時刻を 1 つ書く（正常な要素だけが持ち越しで、正常でない要素の表に行が無いときも、内訳の側で分かるように）。
 * 持ち越した要素が無ければ null。
 */
export function carriedOverElementsNote(items: readonly Carried[], timeZone: string): string | null {
  const oldest = oldestCarriedOver(items)
  if (!oldest) return null
  return `うち ${items.filter((item) => item.carried_over).length} 件は前回の値です（今回は読めませんでした。最も古いものを最後に確かめた時刻: ${formatIsoInTimeZone(oldest.verified_at, timeZone)}）`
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

const isSpeed = (mbps: unknown): mbps is number => typeof mbps === 'number' && mbps > 0

/** Mbps の整数を「10 Gbps」「2.5 Gbps」「100 Mbps」と書く（数と単位の間で折り返さない）。0 以下は速度とみなさない。 */
export function formatLinkSpeed(mbps: unknown): string {
  if (!isSpeed(mbps)) return '不明'
  return mbps >= 1000 ? `${mbps / 1000}\u00a0Gbps` : `${mbps}\u00a0Mbps`
}

function linkText(speedMb: unknown, duplex: unknown): string {
  const speed = isSpeed(speedMb) ? formatLinkSpeed(speedMb) : '速度は不明'
  return `${speed}・${typeof duplex === 'boolean' ? (duplex ? '全二重' : '半二重') : '二重は不明'}`
}

/** 手で決めた速度と二重。値が無ければ自動（オートネゴシエーション）。 */
export function formatConfiguredLink(value: unknown): string {
  if (!isObj(value) || value.configured_speed_mb === undefined) return '不明'
  if (value.configured_speed_mb === null) return '自動'
  return !isSpeed(value.configured_speed_mb) ? '不明' : linkText(value.configured_speed_mb, value.configured_duplex)
}

/** リンクの有無。``up``・``down`` 以外（切り詰めた値など）は、リンクなしとみなさず null。 */
export function pnicLinkState(value: unknown): 'up' | 'down' | null {
  return isObj(value) && (value.link === 'up' || value.link === 'down') ? value.link : null
}

/**
 * 物理 NIC の印。最大より遅い速度と半二重に付ける。リンクなしには付けない（使っていない NIC は、いつもリンクなし
 * だから。Issue #567 の計画書 2.5）。
 */
export function pnicMarks(value: unknown): string[] {
  if (!isObj(value) || value.link !== 'up') return []
  const slow = isSpeed(value.speed_mb) && isSpeed(value.max_speed_mb) && value.speed_mb < value.max_speed_mb
  return [...(slow ? ['最大より低速'] : []), ...(value.duplex === false ? ['要確認'] : [])]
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

function expiryText(iso: unknown, timeZone: string, nowMs: number, formatTime: TimeFormatter): string {
  if (typeof iso !== 'string') return '期限を読めません'
  const left = daysLeft(iso, nowMs)
  const rest = left === null ? '' : left < 0 ? `（${-left} 日前に切れました）` : `（あと ${left} 日）`
  return `期限 ${formatTime(iso, timeZone)}${rest}`
}

const seconds = (value: unknown) => (typeof value === 'number' ? `${Math.abs(value)} 秒` : '不明')

/** キーごとの値の書き方。部品の無いキーは ``null`` を返し、呼ぶ側が JSON の文字列にする。 */
function describe(key: string, v: Obj, timeZone: string, nowMs: number, formatTime: TimeFormatter = screenTime): string | null {
  const time = (iso: unknown) => (typeof iso === 'string' ? formatTime(iso, timeZone) : '不明')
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
      if (!v.runtime) return 'vCenter がホストの健全性の情報を返しませんでした。'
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
      return v.not_after ? expiryText(v.not_after, timeZone, nowMs, formatTime) : `期限を読めません（vCenter の判定: ${String(v.status ?? '不明')}）`
    case 'vcenter.license': {
      const name = v.license_name ? String(v.license_name) : '名前なし'
      const expiry = v.expiration === 'none' ? '期限なし' : v.expiration === 'unreadable' ? '期限を読めません' : expiryText(v.expires_at, timeZone, nowMs, formatTime)
      return `${name}${v.evaluation ? '（評価版）' : ''}・${expiry}`
    }
    // 要素の値（変化の行に出る）。名前は変化の行の見出しに付けるので、ここでは健全性だけを書く
    case 'host.sensor':
    case 'host.hardware_status': {
      const health = elementHealth(key, v)
      return health === null ? null : healthOf(health).label
    }
    case 'host.pnic': {
      const link = pnicLinkState(v)
      return link === null ? '不明' : link === 'down' ? 'リンクなし' : linkText(v.speed_mb, v.duplex)
    }
    default:
      return null
  }
}

/** 上限を超えた値の汎用の要約（``{truncated, bytes, hash}``）。キーの項目が残っていないので書けない。 */
const isGenericSummary = (v: Obj) => v.truncated === true && 'hash' in v && 'bytes' in v

/**
 * 値の書き方。書き方を決めていない値（部品の無いキー・形の違う値）は、生の値を出さない（名前やアドレスが
 * 入りうるので）。
 */
export function formatStateValue(
  key: string, value: unknown, timeZone: string, nowMs: number, formatTime: TimeFormatter = screenTime,
): string {
  if (value === null || value === undefined) return '—'
  if (!isObj(value)) return UNDESCRIBED_VALUE
  if (isGenericSummary(value)) return OMITTED_VALUE
  return describe(key, value, timeZone, nowMs, formatTime) ?? UNDESCRIBED_VALUE
}

/**
 * 変化の行の切り詰めた値（API は JSON の文字列のまま返す）。JSON として読めれば部品で書き、読めなければ
 * （途中で切れている）生の文字列を出さずに省略と書く。
 */
function truncatedValue(key: string, value: unknown, timeZone: string, nowMs: number): string {
  if (value === null || value === undefined) return '—'
  let parsed: unknown = value
  if (typeof value === 'string') {
    try {
      parsed = JSON.parse(value)
    } catch {
      return OMITTED_VALUE
    }
  }
  if (!isObj(parsed) || isGenericSummary(parsed)) return OMITTED_VALUE
  return describe(key, parsed, timeZone, nowMs) ?? OMITTED_VALUE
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
  // 切り詰めの印は行ごと（どちらの側が切れたかは分からない）なので、両側をそれぞれ読む
  const value = (v: unknown) => (change.truncated ? truncatedValue : formatStateValue)(change.key, v, timeZone, nowMs)
  switch (change.kind) {
    case 'reboot':
      return change.occurred_at
        ? `ホストの再起動（ホストの時計で ${formatIsoInTimeZone(change.occurred_at, timeZone)}）`
        : 'ホストの再起動'
    case 'removed':
      return `${label}: 値が無くなりました（前の値: ${value(change.old_value)}）`
    case 'summary': {
      // 新しい値は消えた要素の数（{removed: n}）
      const removed = isObj(change.new_value) ? change.new_value.removed : null
      return `${label}: 多くの要素が無くなりました${typeof removed === 'number' ? `（${removed} 件）` : ''}`
    }
    default:
      return `${label}: ${value(change.old_value)} → ${value(change.new_value)}`
  }
}

/** センサー・ハードウェアの要素の健全性（センサーは ``health``、ハードウェアは ``status``）。 */
export function elementHealth(key: string, value: unknown): string | null {
  if (!isObj(value)) return null
  const raw = key === 'host.sensor' ? value.health : value.status
  return typeof raw === 'string' ? raw.toLowerCase() : null
}
