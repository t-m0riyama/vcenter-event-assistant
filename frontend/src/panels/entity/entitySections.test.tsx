/**
 * @vitest-environment happy-dom
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { EntitySectionList } from './EntitySectionList'
import { ENTITY_SECTIONS, sectionsFor, type EntitySection, type EntitySectionProps } from './entitySections'

const VC = '11111111-1111-4111-8111-111111111111'

const SECTIONS: EntitySection[] = [
  { id: 'alarms', title: '現在のアラームと発火中のアラート', appliesTo: () => true, render: ({ moid }) => <p>アラーム {moid}</p> },
  { id: 'metrics', title: '主なメトリクス', appliesTo: (kind) => kind === 'vm' || kind === 'host' || kind === 'datastore', render: ({ range }) => <p>メトリクス {range}</p> },
  { id: 'config', title: '構成の差分', appliesTo: (kind) => kind === 'vm' || kind === 'host' || kind === 'cluster', render: () => <p>構成</p> },
]

const PROPS: Omit<EntitySectionProps, 'kind'> = {
  vcenterId: VC,
  moid: 'domain-c7',
  range: '6h',
  active: true,
}

describe('entitySections', () => {
  it('PR B の時点では区画の行は無い（見出しだけ）', () => {
    expect(ENTITY_SECTIONS).toEqual([])
  })

  it('種類の区分で出す区画を選ぶ。種類が分からなければ appliesTo(null) が真の区画だけ', () => {
    expect(sectionsFor('cluster', SECTIONS).map((s) => s.id)).toEqual(['alarms', 'config'])
    expect(sectionsFor('datastore', SECTIONS).map((s) => s.id)).toEqual(['alarms', 'metrics'])
    expect(sectionsFor('network', SECTIONS).map((s) => s.id)).toEqual(['alarms'])
    expect(sectionsFor(null, SECTIONS).map((s) => s.id)).toEqual(['alarms'])
  })

  it('区画ごとに見出しつきの region を描き、対象と期間を渡す', () => {
    render(<EntitySectionList sections={SECTIONS} {...PROPS} kind="cluster" />)
    const alarms = screen.getByRole('region', { name: '現在のアラームと発火中のアラート' })
    expect(within(alarms).getByRole('heading', { level: 3 })).toHaveTextContent('現在のアラームと発火中のアラート')
    expect(alarms).toHaveTextContent('アラーム domain-c7')
    expect(screen.getByRole('region', { name: '構成の差分' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '主なメトリクス' })).not.toBeInTheDocument()
  })

  it('出す区画が無ければ何も描かない', () => {
    const { container } = render(<EntitySectionList sections={[]} {...PROPS} kind="host" />)
    expect(container).toBeEmptyDOMElement()
  })
})
