import { TIMELINE_ROLLING_PRESETS, type TimelineRange } from './timelineHash'

/** 対象の詳細の URL の接頭辞（Issue #553）。 */
export const ENTITY_HASH_PREFIX = '#/entity'

/** 期間のプリセット。タイムラインと同じものを使う（計画書 3 章）。 */
export type EntityRangeKey = (typeof TIMELINE_ROLLING_PRESETS)[number]['key']
export const DEFAULT_ENTITY_RANGE: EntityRangeKey = '24h'

/** 詳細画面が扱う種類の区分（計画書 1.1 の 7 つの種類の名前から決める）。 */
export type EntityKind = 'vm' | 'host' | 'datastore' | 'cluster' | 'network'

const ENTITY_KINDS: Readonly<Record<string, EntityKind>> = {
  VirtualMachine: 'vm',
  HostSystem: 'host',
  Datastore: 'datastore',
  ClusterComputeResource: 'cluster',
  Network: 'network',
  DistributedVirtualPortgroup: 'network',
  OpaqueNetwork: 'network',
}

/** 種類の名前から区分を返す。範囲外の種類（フォルダ・データセンターなど）と不明は null。入口のリンクの判定にも使う。 */
export function entityKindOf(entityType: string | null | undefined): EntityKind | null {
  if (!entityType) return null
  return Object.hasOwn(ENTITY_KINDS, entityType) ? ENTITY_KINDS[entityType] : null
}

/** moid の長さの上限（API の `entity_moid` と同じ）。 */
const MOID_MAX_LENGTH = 256
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function isRangeKey(value: string): value is EntityRangeKey {
  return TIMELINE_ROLLING_PRESETS.some((preset) => preset.key === value)
}

/** タイムラインの期間を詳細画面へ渡す期間にする。直近のプリセットだけを渡し、固定の期間は null（詳細画面の既定で開く）。 */
export function entityRangeOf(range: TimelineRange): EntityRangeKey | null {
  if (range.mode !== 'rolling') return null
  return TIMELINE_ROLLING_PRESETS.find((preset) => preset.durationMs === range.durationMs)?.key ?? null
}

/** 過去の検知の一覧を絞るパターンの ID の形（組み込みのパターンの ID。API の ``pattern`` と同じ 64 文字まで）。 */
const PATTERN_RE = /^[a-z0-9][a-z0-9-]{0,63}$/

/**
 * 対象の詳細の URL。期間は渡したときだけ付ける（省くと 24h で開く）。
 * ``pattern`` は、過去の障害パターンの検知の区画をそのパターンで絞って開くとき（Issue #574 の PR C2）。
 */
export function entityDetailHash(target: {
  vcenterId: string; moid: string; range?: EntityRangeKey | null; pattern?: string | null
}): string {
  const base = `${ENTITY_HASH_PREFIX}/${encodeURIComponent(target.vcenterId)}/${encodeURIComponent(target.moid)}`
  const params = new URLSearchParams()
  if (target.range) params.set('range', target.range)
  if (target.pattern) params.set('pattern', target.pattern)
  const query = params.toString()
  return query ? `${base}?${query}` : base
}

export type ParsedEntityHash =
  | {
    readonly ok: true
    readonly vcenterId: string
    readonly moid: string
    readonly range: EntityRangeKey
    /** 知らない期間を 24h に直したときの理由。 */
    readonly rangeIssue: string | null
    /** 過去の検知の区画を絞るパターン。無い・形が違うときは持たない（絞らずに開く）。 */
    readonly pattern?: string
  }
  | { readonly ok: false; readonly reason: string }

function decode(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

/** 対象の詳細の URL を読む。対象の詳細の URL でなければ null、読めなければ理由を返す（概要には戻さない）。 */
export function entityFromHash(hash: string): ParsedEntityHash | null {
  // 末尾の / は moid に入れない（手で書いた URL。作る側は moid の / を %2F にするので、往復は変わらない）
  const match = /^#\/entity(?:\/([^/?#]*))?(?:\/([^?#]*?))?\/?(?:\?([^#]*))?$/.exec(hash)
  if (!match) return null
  const vcenterId = decode(match[1] ?? '')
  const moid = decode(match[2] ?? '')
  if (!UUID_RE.test(vcenterId)) return { ok: false, reason: 'vCenter の ID が UUID の形ではありません。' }
  if (moid === '') return { ok: false, reason: '対象の moid がありません。' }
  if (moid.length > MOID_MAX_LENGTH) return { ok: false, reason: `対象の moid が ${MOID_MAX_LENGTH} 文字を超えています。` }
  const params = new URLSearchParams(match[3] ?? '')
  const rawPattern = params.get('pattern')
  const pattern = rawPattern !== null && PATTERN_RE.test(rawPattern) ? { pattern: rawPattern } : {}
  const rawRange = params.get('range')
  if (rawRange === null || rawRange === '') {
    return { ok: true, vcenterId, moid, range: DEFAULT_ENTITY_RANGE, rangeIssue: null, ...pattern }
  }
  if (isRangeKey(rawRange)) return { ok: true, vcenterId, moid, range: rawRange, rangeIssue: null, ...pattern }
  return {
    ok: true,
    vcenterId,
    moid,
    range: DEFAULT_ENTITY_RANGE,
    rangeIssue: `期間の指定（${rawRange}）は使えないため、直近 24 時間で表示しています。`,
    ...pattern,
  }
}
