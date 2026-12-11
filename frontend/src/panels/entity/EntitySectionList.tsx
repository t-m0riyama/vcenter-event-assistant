import { useId } from 'react'

import { ENTITY_SECTIONS, sectionsFor, type EntitySection, type EntitySectionProps } from './entitySections'

function EntitySectionFrame({ section, props }: { section: EntitySection; props: EntitySectionProps }) {
  const headingId = useId()
  return (
    <section className="entity-detail__section" aria-labelledby={headingId}>
      {/* tabIndex は区画から見出しへ焦点を移すため（パターンで絞って開いたときの過去の検知の区画） */}
      <h3 id={headingId} className="entity-detail__section-title" tabIndex={-1}>{section.title}</h3>
      {section.render(props)}
    </section>
  )
}

/** 種類に合う区画を順に描く。出す区画が無ければ何も描かない。 */
export function EntitySectionList({ sections = ENTITY_SECTIONS, ...props }: EntitySectionProps & { sections?: readonly EntitySection[] }) {
  const shown = sectionsFor({ kind: props.kind, inInventory: props.inInventory }, sections)
  if (shown.length === 0) return null
  return (
    <div className="entity-detail__sections">
      {shown.map((section) => <EntitySectionFrame key={section.id} section={section} props={props} />)}
    </div>
  )
}
