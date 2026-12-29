import type { TimelineLevel, TimelineSource } from '../../api/schemas'
import { SEVERITY_LABELS } from '../../events/severityLabels'

/** レベルの語。イベント・ログ・インシデントの重大度と同じ語を使う（events/severityLabels.ts）。 */
export const LEVEL_LABELS: Record<TimelineLevel, string> = SEVERITY_LABELS

/** レベルのバッジのクラス。色に加えて、文字（LEVEL_LABELS）でも伝える。 */
export const LEVEL_BADGE_CLASS: Record<TimelineLevel, string> = {
  critical: 'badge badge--error timeline-badge--critical',
  error: 'badge badge--error',
  warning: 'badge badge--warning',
  info: 'badge badge--info',
}

export const KIND_LABELS: Record<TimelineSource, string> = {
  event: 'イベント',
  alert: 'アラート',
  metric: 'メトリクス',
  log: 'ログ',
}

/** vSphere の管理対象の型の短い名前。知らない型はそのまま出す。 */
export const ENTITY_TYPE_LABELS: Readonly<Record<string, string>> = {
  HostSystem: 'ホスト',
  VirtualMachine: 'VM',
  ClusterComputeResource: 'クラスタ',
  Datastore: 'データストア',
  Network: 'ネットワーク',
  DistributedVirtualPortgroup: 'ネットワーク',
  OpaqueNetwork: 'ネットワーク',
}

export const CONFIG_CHANGE_LABELS: ReadonlyMap<string, string> = new Map([
  ['vm_reconfigure', 'VM の構成変更'],
  ['maintenance_enter', 'メンテナンスモードに入った'],
  ['maintenance_exit', 'メンテナンスモードを出た'],
  ['cluster_config', 'クラスタの設定の変更'],
  ['network_config', 'ネットワークの設定の変更'],
  ['storage_config', 'ストレージの設定の変更'],
  ['resource_config', 'リソースの割り当ての変更'],
  ['host_config', 'ホストの設定の変更'],
  ['host_access', 'ホストのアクセスの設定の変更'],
  ['permission', '権限とロールの変更'],
  ['inventory', 'インベントリの変更'],
  ['upgrade', 'アップグレード'],
])

/** 一覧の行に出すメッセージの抜粋。長いときは省略記号を付ける。 */
export function excerpt(text: string | null | undefined, max = 90): string {
  const flat = (text ?? '').replace(/\s+/g, ' ').trim()
  return flat.length > max ? `${flat.slice(0, max)}…` : flat
}

/** 割合（%）の書き方。小数は 2 桁まで、末尾の 0 は書かない（80 → 80%、82.5 → 82.5%、82.55 → 82.55%）。 */
export function formatPct(value: number): string {
  return `${Number(value.toFixed(2))}%`
}

/** タイトルが対象名で始まるか。始まるときは、対象名と並べて出すと名前が重なる。 */
export function titleStartsWithEntity(title: string, entityName: string | null | undefined): boolean {
  return Boolean(entityName) && title.startsWith(entityName!) && title.length > entityName!.length
}

/** 行の対象名・題・ログの項目を読むのに要る部分。 */
export type LabeledItem = {
  kind?: TimelineSource
  title: string
  entity_name?: string | null
  ref?: { log_host?: string | null; log_kind?: string | null }
}

/**
 * ログの行に入っている、集めたホストの表記とログの種類（Issue #569）。対象名は表記と違うことがあるので、
 * 対象名や題から推測しない。項目の無い保存済みの結果では null（対象名が表記、題が「表記 種類」の形）。
 */
function logSource({ kind, ref }: LabeledItem): { host: string; logKind: string } | null {
  if (kind !== 'log' || ref?.log_host == null || ref.log_kind == null) return null
  return { host: ref.log_host, logKind: ref.log_kind }
}

/** ログの行の、集めたホストの表記。ログでない行は null。 */
export function itemLogHost(item: LabeledItem): string | null {
  if (item.kind !== 'log') return null
  return logSource(item)?.host ?? item.entity_name ?? null
}

/** ログの行の、ログの種類。ログでない行と、読み取れない行は null。 */
export function itemLogKind(item: LabeledItem): string | null {
  if (item.kind !== 'log') return null
  const source = logSource(item)
  if (source) return source.logKind || null
  const host = item.entity_name
  return host && item.title.startsWith(`${host} `) ? item.title.slice(host.length + 1) || null : null
}

/** 題に対象名が入っていて、並べて出すと重なるか。ログの行は、前方一致ではなくホストの表記と比べる。 */
export function itemTitleIncludesEntity(item: LabeledItem): boolean {
  const source = logSource(item)
  return source ? Boolean(item.entity_name) && item.entity_name === source.host : titleStartsWithEntity(item.title, item.entity_name)
}

/**
 * 対象名と並べて出すときの題。題に入っている対象名は除く。
 * ログの行で対象名とホストの表記が違えば、どちらの名前も分かるように「種類（表記）」にする。
 */
export function itemTitleBesideEntity(item: LabeledItem): string {
  const { title, entity_name: name } = item
  if (!name) return title
  const source = logSource(item)
  if (source) return name === source.host ? source.logKind.trim() || title : `${source.logKind}（${source.host}）`
  return titleStartsWithEntity(title, name) ? title.slice(name.length).trim() || title : title
}
