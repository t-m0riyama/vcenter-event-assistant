import type { ReactNode } from 'react'

import type { EntityKind, EntityRangeKey } from '../../routing/entityHash'
import { EntityAlarmSection } from './EntityAlarmSection'
import { EntityDetectionHistorySection } from './EntityDetectionHistorySection'
import { EntityEventSection } from './EntityEventSection'
import { EntityIncidentSection } from './EntityIncidentSection'
import { EntityMetricSection } from './EntityMetricSection'
import { EntityRelationSection } from './EntityRelationSection'
import { EntityStateSection } from './EntityStateSection'
import type { EntityPeriodRange } from './useEntityPeriod'

/**
 * 区画を出すかの判定に使う、対象の状態（計画書 4.1）。
 *
 * - ``kind``: 種類の区分。分からないとき（種類の名前が null）は null。構成の記録に無い対象では、イベントから補った種類。
 * - ``inInventory``: 構成の記録にある対象か（summary の状態が ``ok``・``stale``・``absent_at_time``）。
 *   ``not_recorded``・``unknown_target`` では偽。種類が分かっても、構成の記録で決まる区画は出さない。
 */
export type EntitySectionTarget = {
  readonly kind: EntityKind | null
  readonly inInventory: boolean
}

/** 区画の部品に渡す値（計画書 4.1）。読み込みは各区画の部品が持つ（区画ごとに失敗を分けるため）。 */
export type EntitySectionProps = EntitySectionTarget & {
  readonly vcenterId: string
  readonly moid: string
  /** 種類の名前（``DistributedVirtualPortgroup`` など）。分からないときは null。区分（``kind``）では分かれない判定に使う。 */
  readonly entityType: string | null
  readonly range: EntityRangeKey
  /**
   * 区画が読む期間（パネルが 1 回だけ決め、全区画に同じ値を渡す。``useEntityPeriod``）。区画は自分で時刻を読まない。
   */
  readonly period: EntityPeriodRange
  /** パネルが期間を決め直した回数。期間を持たない部分（現在のアラームなど）も、これが変わったら取り直す。 */
  readonly refreshRevision: number
  /** 詳細画面が表示中か。隠れている間は読み込みを止める。 */
  readonly active: boolean
  /**
   * 性能の収集の間隔（秒。サーバーの設定 ``perf_sample_interval_seconds``）。メトリクスの区画が ``limit`` を決めるのに使う。
   * 設定を読む前は null（区画は下限の 60 秒とみなす）。
   */
  readonly perfSampleIntervalSeconds?: number | null
  /**
   * 見出しに出す件数を知らせる（計画書 4.1。件数は見出しの API ではなく区画の応答から作り、自動更新で食い違わない）。
   * 分からないときは null。``stale`` は、取り直しに失敗して前回の値を出しているとき真。
   */
  readonly reportCount?: (key: EntityCountKey, count: number | null, stale: boolean) => void
  /**
   * 見出しの対象が今の一覧から消えた時刻（summary の ``target.removed_at``）。消えていなければ null。
   * 関係の区画は、これがあれば影響範囲を読まず、消えた時刻の前後のタイムラインへ案内する。
   */
  readonly removedAt?: string | null
  /** 過去の検知の区画を絞るパターン（URL の ``pattern``。Issue #574 の PR C2）。 */
  readonly pattern?: string | null
  /** イベントの保持期間（日。サーバーの設定 ``event_retention_days``）。読む前は null。 */
  readonly eventRetentionDays?: number | null
}

/**
 * 見出しに出す件数の種類。``alarms`` は現在の重大アラーム、``alerts`` は発火中のアラート、``incidents`` は
 * 紐付いている過去のインシデント（解決済みを含む）。
 */
export type EntityCountKey = 'alarms' | 'alerts' | 'incidents'

/**
 * 区画の定義。区画を足すときは ``ENTITY_SECTIONS`` に 1 行を足す。
 *
 * ``appliesTo`` で出すかを決める。moid だけで引ける履歴の区画（アラーム・アラート、イベント、過去のインシデント）は
 * ``historySection``（いつも出す）。構成の記録で決まる区画（メトリクス、関係、現在の状態）は ``inventorySection`` で、
 * 構成の記録にある対象の、挙げた種類だけに出す。
 */
export type EntitySection = {
  readonly id: string
  readonly title: string
  readonly appliesTo: (target: EntitySectionTarget) => boolean
  readonly render: (props: EntitySectionProps) => ReactNode
}

/** 履歴の区画。種類が分からなくても、構成の記録に無くても出す。 */
export function historySection(): boolean {
  return true
}

/** 構成の記録で決まる区画。構成の記録にある対象で、種類が ``kinds`` のどれかのときだけ出す。 */
export function inventorySection(...kinds: readonly EntityKind[]): (target: EntitySectionTarget) => boolean {
  return ({ kind, inInventory }) => inInventory && kind !== null && kinds.includes(kind)
}

/** 詳細画面の区画の一覧（上から並べる順）。 */
export const ENTITY_SECTIONS: readonly EntitySection[] = [
  // 現在のアラーム・発火中のアラート・期間のアラームの区間（PR C、計画書 6.1）。moid だけで引けるので、いつも出す
  { id: 'alarms', title: 'アラームとアラート', appliesTo: historySection, render: (props) => <EntityAlarmSection {...props} /> },
  // 直近のイベントと構成の差分（PR D、計画書 6.2・6.3）。イベントは moid だけで引けるので、いつも出す。構成の差分は区画の中で種類を見る
  { id: 'events', title: '直近のイベントと構成の差分', appliesTo: historySection, render: (props) => <EntityEventSection {...props} /> },
  // 過去の障害パターンの検知（Issue #574 の PR C2、計画書 3.6）。記録は moid で引くので、いつも出す
  {
    id: 'detections',
    title: '過去の障害パターンの検知',
    appliesTo: historySection,
    render: (props) => <EntityDetectionHistorySection {...props} />,
  },
  // 主なメトリクス（PR E、計画書 6.4）。指標は構成の記録にある対象の、ホスト・VM・データストアだけにある
  { id: 'metrics', title: '主なメトリクス', appliesTo: inventorySection('host', 'vm', 'datastore'), render: (props) => <EntityMetricSection {...props} /> },
  // 関係する対象（PR F、計画書 6.5）。影響範囲は構成の記録に無い対象（unknown_target・not_recorded）では空を返すので、記録のある対象だけ
  {
    id: 'relations',
    title: '関係する対象',
    appliesTo: inventorySection('host', 'vm', 'datastore', 'cluster', 'network'),
    render: (props) => <EntityRelationSection {...props} />,
  },
  // 紐付いている過去のインシデント（PR F、計画書 6.6）。写しの moid で引くので、いつも出す
  {
    id: 'incidents',
    title: '紐付いている過去のインシデント（解決済みを含む）',
    appliesTo: historySection,
    render: (props) => <EntityIncidentSection {...props} />,
  },
  // 現在の状態と期間の状態の変化（PR G、計画書 6.7）。状態のキーは構成の記録にある VM・ホスト・データストアだけにある
  {
    id: 'states',
    title: '現在の状態',
    appliesTo: inventorySection('host', 'vm', 'datastore'),
    render: (props) => <EntityStateSection {...props} />,
  },
]

export function sectionsFor(target: EntitySectionTarget, sections: readonly EntitySection[] = ENTITY_SECTIONS): EntitySection[] {
  return sections.filter((section) => section.appliesTo(target))
}
