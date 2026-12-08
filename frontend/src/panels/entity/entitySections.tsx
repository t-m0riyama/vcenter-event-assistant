import type { ReactNode } from 'react'

import type { EntityKind, EntityRangeKey } from '../../routing/entityHash'

/** 区画の部品に渡す値（計画書 4.1）。読み込みは各区画の部品が持つ（区画ごとに失敗を分けるため）。 */
export type EntitySectionProps = {
  readonly vcenterId: string
  readonly moid: string
  /** 種類の区分。分からないとき（種類の名前が null）は null。 */
  readonly kind: EntityKind | null
  readonly range: EntityRangeKey
  /** 詳細画面が表示中か。隠れている間は読み込みと自動更新を止める。 */
  readonly active: boolean
}

/**
 * 区画の定義。区画を足すときは ``ENTITY_SECTIONS`` に 1 行を足す。
 *
 * ``appliesTo`` は種類の区分で出すかを決める。種類が分からないとき（``null``）に出すのは、
 * moid だけで引ける履歴の区画（アラーム・アラート、イベント、過去のインシデント）だけにする。
 */
export type EntitySection = {
  readonly id: string
  readonly title: string
  readonly appliesTo: (kind: EntityKind | null) => boolean
  readonly render: (props: EntitySectionProps) => ReactNode
}

/** 詳細画面の区画の一覧（上から並べる順）。PR B の時点では見出しだけで、区画は PR C 以降で足す。 */
export const ENTITY_SECTIONS: readonly EntitySection[] = []

export function sectionsFor(kind: EntityKind | null, sections: readonly EntitySection[] = ENTITY_SECTIONS): EntitySection[] {
  return sections.filter((section) => section.appliesTo(kind))
}
